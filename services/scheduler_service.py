"""
Scheduler Service - Manages calendar synchronization and worker scheduling.

Every scheduled task runs inside ONE application context (= one SQLAlchemy
session). Earlier versions opened nested app contexts per helper, which gave
each helper its own session: updates made to objects loaded in the outer
session were silently never committed.
"""
import hashlib
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from apscheduler.schedulers.background import BackgroundScheduler

from database.models import db, User, CalendarConnection, Meeting, WorkerJob
from providers.calendar_provider import CalendarProviderFactory
from utils.logger import setup_logger
from utils.timeutil import utcnow, parse_event_time, is_all_day, iso_utc, from_timestamp

logger = setup_logger()

# Statuses that mean "a job for this meeting is already in flight"
ACTIVE_JOB_STATUSES = ('pending', 'assigned', 'joining', 'recording', 'transcribing', 'summarizing')

JOIN_LEAD_MINUTES = 2      # join this many minutes before start
LOOKAHEAD_MINUTES = 10     # create jobs for meetings starting within this window
SYNC_INTERVAL_MINUTES = 5


class SchedulerService:
    def __init__(self, app):
        self.app = app
        self.is_running = False
        self.scheduler = BackgroundScheduler(timezone='UTC')
        self.provider_factory = CalendarProviderFactory()

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        """Start the scheduler (non-blocking)."""
        if self.is_running:
            return
        logger.info("Starting Scheduler Service...")

        now = datetime.now()
        # Run sync + scheduling right away instead of waiting 5 minutes
        self.scheduler.add_job(self.sync_all_calendars, 'interval', minutes=SYNC_INTERVAL_MINUTES,
                               id='calendar_sync', next_run_time=now, max_instances=1, coalesce=True)
        self.scheduler.add_job(self.schedule_upcoming_meetings, 'interval', minutes=1,
                               id='meeting_scheduler', next_run_time=now + timedelta(seconds=15),
                               max_instances=1, coalesce=True)
        self.scheduler.add_job(self.cleanup_completed_jobs, 'interval', hours=6,
                               id='cleanup_jobs', max_instances=1)
        self.scheduler.start()
        self.is_running = True
        logger.info("Scheduler Service started")

    def stop(self):
        logger.info("Stopping Scheduler Service...")
        self.is_running = False
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    # ------------------------------------------------------------------ OAuth
    def get_auth_url(self, provider: str, state: Optional[str] = None) -> Optional[str]:
        provider_instance = self.provider_factory.create_provider(provider)
        return provider_instance.get_auth_url(state=state)

    def store_credentials(self, provider: str, credentials: dict) -> bool:
        """Store OAuth credentials (call inside a request/app context)."""
        user_email = credentials.get('email')
        if not user_email:
            logger.error("User email is required to store calendar credentials")
            return False
        try:
            user = User.query.filter_by(email=user_email).first()
            if not user:
                user = User(email=user_email)
                db.session.add(user)
                db.session.flush()

            connection = CalendarConnection.query.filter_by(
                user_id=user.id, provider=provider, email=user_email
            ).first()
            if not connection:
                connection = CalendarConnection(user_id=user.id, provider=provider, email=user_email)
                db.session.add(connection)

            connection.access_token = credentials['access_token']
            # Google only returns a refresh token on first consent; keep the old one otherwise
            if credentials.get('refresh_token'):
                connection.refresh_token = credentials['refresh_token']
            if credentials.get('expires_at'):
                connection.expires_at = from_timestamp(credentials['expires_at'])
            connection.status = 'active'
            db.session.commit()
            logger.info(f"Stored credentials for {provider}: {user_email}")
            connection_id = connection.id
        except Exception as e:
            logger.exception(f"Failed to store credentials for {provider}: {e}")
            db.session.rollback()
            return False

        # Pull events immediately so the dashboard isn't empty for 5 minutes
        try:
            self._sync_connection(db.session.get(CalendarConnection, connection_id))
        except Exception as e:
            logger.warning(f"Initial sync after connect failed: {e}")
        return True

    def disconnect(self, connection_id: int) -> bool:
        connection = db.session.get(CalendarConnection, connection_id)
        if not connection:
            return False
        db.session.delete(connection)
        db.session.commit()
        return True

    # ------------------------------------------------------------------ calendar sync
    def sync_all_calendars(self):
        with self.app.app_context():
            connections = CalendarConnection.query.filter_by(status='active').all()
            logger.info(f"Syncing {len(connections)} calendar connection(s)...")
            for connection in connections:
                try:
                    self._sync_connection(connection)
                except Exception as e:
                    logger.exception(f"Failed to sync calendar connection {connection.id}: {e}")
                    db.session.rollback()

    def _provider_for(self, connection: CalendarConnection):
        return self.provider_factory.create_provider(connection.provider, {
            'access_token': connection.access_token,
            'refresh_token': connection.refresh_token,
            'expires_at': connection.expires_at,
        })

    def _ensure_fresh_token(self, connection: CalendarConnection) -> bool:
        # Refresh a minute early to avoid using a token that expires mid-request
        if not connection.expires_at or connection.expires_at > utcnow() + timedelta(minutes=1):
            return True
        logger.info(f"Refreshing access token for {connection.email}")
        new_credentials = self._provider_for(connection).refresh_access_token()
        if not new_credentials:
            connection.status = 'expired'
            db.session.commit()
            logger.error(f"Token refresh failed for {connection.email}; reconnect the calendar")
            return False
        connection.access_token = new_credentials['access_token']
        if new_credentials.get('refresh_token'):
            connection.refresh_token = new_credentials['refresh_token']
        connection.expires_at = from_timestamp(new_credentials['expires_at'])
        db.session.commit()
        return True

    def _sync_connection(self, connection: CalendarConnection):
        if not self._ensure_fresh_token(connection):
            return

        start_time = utcnow()
        end_time = start_time + timedelta(days=7)
        events = self._provider_for(connection).get_events(start_time, end_time)

        seen = 0
        for event in events:
            try:
                if self._upsert_meeting(event, connection):
                    seen += 1
            except Exception as e:
                logger.warning(f"Skipping event {event.get('id')}: {e}")

        connection.last_sync = utcnow()
        db.session.commit()
        logger.info(f"Synced {seen} meeting(s) from {connection.provider}: {connection.email}")

    @staticmethod
    def generate_meeting_id(event: Dict, connection: CalendarConnection) -> str:
        """
        Stable ID per calendar event. The previous implementation hashed the
        title + start time, so renaming or moving a meeting created a duplicate.
        Meetings with the same join URL and start time are still deduplicated
        across calendars so two attendees don't send two bots.
        """
        if event.get('meeting_url'):
            key = f"url:{event['meeting_url']}|{event['start_time']}"
        else:
            key = f"event:{connection.provider}:{connection.email}:{event['id']}"
        return hashlib.sha1(key.encode()).hexdigest()

    def _upsert_meeting(self, event: Dict, connection: CalendarConnection) -> bool:
        if is_all_day(event.get('start_time')):
            return False  # all-day events are never joinable meetings
        start = parse_event_time(event['start_time'])
        end = parse_event_time(event['end_time']) or start + timedelta(hours=1)

        meeting_id = self.generate_meeting_id(event, connection)
        meeting = db.session.get(Meeting, meeting_id)
        if meeting is None:
            meeting = Meeting(id=meeting_id, calendar_connection_id=connection.id)
            db.session.add(meeting)
            logger.info(f"New meeting: {event['title']}")

        meeting.title = event.get('title') or 'Untitled meeting'
        meeting.description = event.get('description', '')
        meeting.start_time = start
        meeting.end_time = end
        meeting.platform = event.get('platform', 'other')
        meeting.meeting_url = event.get('meeting_url')
        meeting.organizer = event.get('organizer', '')
        meeting.attendees = event.get('attendees', [])
        if event.get('cancelled') and meeting.status == 'scheduled':
            meeting.status = 'cancelled'
        return True

    # ------------------------------------------------------------------ job scheduling
    def schedule_upcoming_meetings(self):
        with self.app.app_context():
            try:
                now = utcnow()
                meetings = Meeting.query.filter(
                    Meeting.start_time <= now + timedelta(minutes=LOOKAHEAD_MINUTES),
                    Meeting.end_time > now,          # still running is fine: join late
                    Meeting.status == 'scheduled',
                    Meeting.meeting_url.isnot(None),
                ).all()
                for meeting in meetings:
                    if not has_active_or_finished_job(meeting.id):
                        create_worker_job(meeting, meeting.start_time - timedelta(minutes=JOIN_LEAD_MINUTES))
                db.session.commit()
            except Exception as e:
                logger.exception(f"Error scheduling upcoming meetings: {e}")
                db.session.rollback()

    def cleanup_completed_jobs(self):
        with self.app.app_context():
            try:
                cutoff = utcnow() - timedelta(days=7)
                deleted = WorkerJob.query.filter(
                    WorkerJob.status.in_(['completed', 'failed', 'cancelled']),
                    WorkerJob.completed_at < cutoff,
                ).delete(synchronize_session=False)
                db.session.commit()
                logger.info(f"Cleaned up {deleted} old worker job(s)")
            except Exception as e:
                logger.exception(f"Failed to clean up old jobs: {e}")
                db.session.rollback()

    # ------------------------------------------------------------------ queries (request context)
    def get_upcoming_meetings(self, limit: int = 50) -> List[Dict]:
        meetings = Meeting.query.filter(
            Meeting.end_time >= utcnow(),
            Meeting.status != 'cancelled',
            Meeting.platform != 'upload',
        ).order_by(Meeting.start_time.asc()).limit(limit).all()
        return [meeting_to_dict(m) for m in meetings]


# ---------------------------------------------------------------------- shared helpers
def latest_job(meeting_id: str) -> Optional[WorkerJob]:
    return WorkerJob.query.filter_by(meeting_id=meeting_id).order_by(WorkerJob.id.desc()).first()


def has_active_or_finished_job(meeting_id: str) -> bool:
    """Auto-scheduling creates at most one job per meeting (retries reuse it)."""
    return WorkerJob.query.filter_by(meeting_id=meeting_id).first() is not None


def create_worker_job(meeting: Meeting, scheduled_time: datetime) -> WorkerJob:
    job = WorkerJob(meeting_id=meeting.id, scheduled_time=scheduled_time, status='pending')
    db.session.add(job)
    logger.info(f"Scheduled worker for '{meeting.title}' at {scheduled_time} UTC")
    return job


def meeting_to_dict(meeting: Meeting) -> Dict:
    job = latest_job(meeting.id)
    return {
        'id': meeting.id,
        'title': meeting.title,
        'start_time': iso_utc(meeting.start_time),
        'end_time': iso_utc(meeting.end_time),
        'platform': meeting.platform,
        'meeting_url': meeting.meeting_url,
        'organizer': meeting.organizer,
        'attendees': meeting.attendees,
        'status': meeting.status,
        'worker_status': job.status if job else 'not_scheduled',
        'worker_error': job.error_message if job else None,
        'has_transcript': bool(meeting.transcriptions),
    }
