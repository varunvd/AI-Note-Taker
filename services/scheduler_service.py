"""
Scheduler Service - Manages calendar synchronization and worker scheduling
"""
import time
import threading
from datetime import datetime, timedelta
from typing import List, Dict, Optional
import hashlib
import os

from database.models import db, User, CalendarConnection, Meeting, WorkerJob
from providers.calendar_provider import CalendarProviderFactory
from utils.logger import setup_logger
from apscheduler.schedulers.background import BackgroundScheduler

logger = setup_logger()

class SchedulerService:
    def __init__(self):
        self.is_running = False
        self.scheduler = BackgroundScheduler()
        self.provider_factory = CalendarProviderFactory()
        self._stop_event = threading.Event()

    def start(self):
        """Start the scheduler service"""
        logger.info("Starting Scheduler Service...")
        self.is_running = True

        # Start the APScheduler
        self.scheduler.start()

        # Schedule recurring tasks
        self.scheduler.add_job(
            func=self.sync_all_calendars,
            trigger='interval',
            minutes=5,
            id='calendar_sync'
        )

        self.scheduler.add_job(
            func=self.schedule_upcoming_meetings,
            trigger='interval',
            minutes=5,
            id='meeting_scheduler'
        )

        self.scheduler.add_job(
            func=self.cleanup_completed_jobs,
            trigger='interval',
            hours=6,
            id='cleanup_jobs'
        )

        logger.info("Scheduler Service started successfully")

        # Keep the service running
        try:
            while self.is_running and not self._stop_event.is_set():
                time.sleep(1)
        except KeyboardInterrupt:
            self.stop()

    def stop(self):
        """Stop the scheduler service"""
        logger.info("Stopping Scheduler Service...")
        self.is_running = False
        self.scheduler.shutdown()
        self._stop_event.set()
        logger.info("Scheduler Service stopped")

    def get_auth_url(self, provider: str) -> Optional[str]:
        """Get OAuth authorization URL for calendar provider"""
        try:
            provider_instance = self.provider_factory.create_provider(provider)
            return provider_instance.get_auth_url()
        except Exception as e:
            logger.error(f"Failed to get auth URL for {provider}: {e}")
            return None

    def handle_oauth_callback(self, provider: str, code: str, user_email: str = None) -> bool:
        """Handle OAuth callback and store credentials"""
        try:
            provider_instance = self.provider_factory.create_provider(provider)
            credentials = provider_instance.exchange_code_for_tokens(code)

            if not credentials:
                logger.error(f"Failed to exchange code for tokens: {provider}")
                return False

            return self._store_credentials(provider, credentials, user_email)

        except Exception as e:
            logger.error(f"Failed to handle OAuth callback for {provider}: {e}")
            db.session.rollback()
            return False

    def handle_oauth_callback_with_credentials(self, provider: str, credentials: dict, user_email: str) -> bool:
        """Handle OAuth callback with pre-fetched credentials"""
        try:
            return self._store_credentials(provider, credentials, user_email)
        except Exception as e:
            logger.error(f"Failed to handle OAuth callback with credentials for {provider}: {e}")
            db.session.rollback()
            return False

    def _store_credentials(self, provider: str, credentials: dict, user_email: str) -> bool:
        """Store OAuth credentials in database"""
        try:
            # Get or create user
            if not user_email:
                logger.error("User email is required for OAuth callback")
                return False
                
            user = User.query.filter_by(email=user_email).first()
            if not user:
                user = User(email=user_email)
                db.session.add(user)
                db.session.flush()

            # Store calendar connection
            connection = CalendarConnection.query.filter_by(
                user_id=user.id,
                provider=provider,
                email=credentials.get('email', user_email)
            ).first()

            if not connection:
                connection = CalendarConnection(
                    user_id=user.id,
                    provider=provider,
                    email=credentials.get('email', user_email)
                )
                db.session.add(connection)

            connection.access_token = credentials['access_token']
            connection.refresh_token = credentials.get('refresh_token')
            
            # Convert expires_at from timestamp to datetime
            expires_at = credentials.get('expires_at')
            if expires_at:
                from datetime import datetime
                connection.expires_at = datetime.fromtimestamp(expires_at)
            
            connection.status = 'active'
            connection.last_sync = datetime.utcnow()

            db.session.commit()
            logger.info(f"Successfully stored credentials for {provider}: {user_email}")
            return True

        except Exception as e:
            logger.error(f"Failed to store credentials for {provider}: {e}")
            db.session.rollback()
            return False

    def sync_all_calendars(self):
        """Sync events from all connected calendars"""
        logger.info("Starting calendar sync for all connections...")
        
        from app import app
        with app.app_context():
            connections = CalendarConnection.query.filter_by(status='active').all()

            for connection in connections:
                try:
                    self.sync_calendar_connection(connection)
                except Exception as e:
                    logger.error(f"Failed to sync calendar connection {connection.id}: {e}")

    def sync_calendar_connection(self, connection: CalendarConnection):
        """Sync events from a specific calendar connection"""
        try:
            from app import app
            with app.app_context():
                # Check if token is expired and refresh if needed
                if connection.expires_at and connection.expires_at < datetime.utcnow():
                    logger.info(f"Token expired for {connection.email}, refreshing...")
                    try:
                        provider = self.provider_factory.create_provider(
                            connection.provider,
                            {
                                'access_token': connection.access_token,
                                'refresh_token': connection.refresh_token,
                                'expires_at': connection.expires_at
                            }
                        )
                        
                        new_credentials = provider.refresh_access_token()
                        if new_credentials:
                            connection.access_token = new_credentials['access_token']
                            if isinstance(new_credentials['expires_at'], (int, float)):
                                connection.expires_at = datetime.fromtimestamp(new_credentials['expires_at'])
                            else:
                                connection.expires_at = new_credentials['expires_at']
                            db.session.commit()
                            logger.info(f"Token refreshed for {connection.email}")
                        else:
                            logger.error(f"Failed to refresh token for {connection.email}")
                            return
                    except Exception as refresh_error:
                        logger.error(f"Error refreshing token for {connection.email}: {refresh_error}")
                        return
                
                # Create provider with current credentials
                provider = self.provider_factory.create_provider(
                    connection.provider,
                    {
                        'access_token': connection.access_token,
                        'refresh_token': connection.refresh_token,
                        'expires_at': connection.expires_at
                    }
                )

                # Get events for the next 7 days
                start_time = datetime.utcnow()
                end_time = start_time + timedelta(days=7)

                events = provider.get_events(start_time, end_time)

                for event in events:
                    self.process_calendar_event(event, connection)

                # Update last sync time
                connection.last_sync = datetime.utcnow()
                db.session.commit()

                logger.info(f"Synced {len(events)} events from {connection.provider}: {connection.email}")

        except Exception as e:
            logger.error(f"Failed to sync calendar connection {connection.id}: {e}")
            db.session.rollback()

    def process_calendar_event(self, event: Dict, connection: CalendarConnection):
        """Process a calendar event and create/update meeting record"""
        try:
            from app import app
            with app.app_context():
                # Generate meeting ID from event data for deduplication
                meeting_id = self.generate_meeting_id(event)

                # Check if meeting already exists
                existing_meeting = Meeting.query.filter_by(id=meeting_id).first()

                if existing_meeting:
                    # Update existing meeting
                    self.update_meeting_from_event(existing_meeting, event, connection)
                else:
                    # Create new meeting
                    self.create_meeting_from_event(meeting_id, event, connection)

        except Exception as e:
            logger.error(f"Failed to process calendar event: {e}")

    def generate_meeting_id(self, event: Dict) -> str:
        """Generate a unique meeting ID for deduplication"""
        # Use title, start time, and meeting URL for uniqueness
        hash_input = f"{event['title']}_{event['start_time']}_{event.get('meeting_url', '')}"
        return hashlib.md5(hash_input.encode()).hexdigest()

    def create_meeting_from_event(self, meeting_id: str, event: Dict, connection: CalendarConnection):
        """Create a new meeting from calendar event"""
        from app import app
        with app.app_context():
            meeting = Meeting(
                id=meeting_id,
                title=event['title'],
                description=event.get('description', ''),
                start_time=datetime.fromisoformat(event['start_time'].replace('Z', '+00:00')),
                end_time=datetime.fromisoformat(event['end_time'].replace('Z', '+00:00')),
                platform=event.get('platform', 'other'),
                meeting_url=event.get('meeting_url'),
                organizer=event.get('organizer', ''),
                attendees=event.get('attendees', []),
                calendar_connection_id=connection.id
            )

            db.session.add(meeting)
            db.session.commit()
            logger.info(f"Created new meeting: {meeting.title}")

    def update_meeting_from_event(self, meeting: Meeting, event: Dict, connection: CalendarConnection):
        """Update existing meeting from calendar event"""
        from app import app
        with app.app_context():
            meeting.title = event['title']
            meeting.description = event.get('description', '')
            meeting.start_time = datetime.fromisoformat(event['start_time'].replace('Z', '+00:00'))
            meeting.end_time = datetime.fromisoformat(event['end_time'].replace('Z', '+00:00'))
            meeting.platform = event.get('platform', 'other')
            meeting.meeting_url = event.get('meeting_url')
            meeting.organizer = event.get('organizer', '')
            meeting.attendees = event.get('attendees', [])
            meeting.updated_at = datetime.utcnow()

            db.session.commit()
            logger.debug(f"Updated meeting: {meeting.title}")

    def schedule_upcoming_meetings(self):
        """Schedule workers for upcoming meetings"""
        logger.debug("Checking for meetings to schedule...")

        try:
            from app import app
            
            with app.app_context():
                # Find meetings that start within the next 10 minutes and aren't scheduled yet
                cutoff_time = datetime.utcnow() + timedelta(minutes=10)
                buffer_time = datetime.utcnow() + timedelta(minutes=2)  # 2-minute buffer

                meetings = Meeting.query.filter(
                    Meeting.start_time <= cutoff_time,
                    Meeting.start_time >= buffer_time,
                    Meeting.status == 'scheduled',
                    Meeting.meeting_url.isnot(None)  # Only meetings with URLs
                ).all()

                for meeting in meetings:
                    # Check if worker job already exists with pending status
                    existing_job = WorkerJob.query.filter_by(
                        meeting_id=meeting.id,
                        status='pending'
                    ).first()
                    if not existing_job:
                        self.create_worker_job(meeting)
        except Exception as e:
            logger.error(f"Error scheduling upcoming meetings: {e}")

    def create_worker_job(self, meeting: Meeting):
        """Create a worker job for a meeting"""
        try:
            from app import app
            with app.app_context():
                # Schedule worker to join 2 minutes before meeting start
                scheduled_time = meeting.start_time - timedelta(minutes=2)

                worker_job = WorkerJob(
                    meeting_id=meeting.id,
                    scheduled_time=scheduled_time,
                    status='pending'
                )

                db.session.add(worker_job)
                db.session.commit()

                logger.info(f"Scheduled worker for meeting: {meeting.title} at {scheduled_time}")

        except Exception as e:
            logger.error(f"Failed to create worker job for meeting {meeting.id}: {e}")
            db.session.rollback()

    def cleanup_completed_jobs(self):
        """Clean up old completed worker jobs"""
        try:
            from app import app
            with app.app_context():
                cutoff_time = datetime.utcnow() - timedelta(days=7)

                old_jobs = WorkerJob.query.filter(
                    WorkerJob.status.in_(['completed', 'failed']),
                    WorkerJob.completed_at < cutoff_time
                ).all()

                for job in old_jobs:
                    db.session.delete(job)

                db.session.commit()
                logger.info(f"Cleaned up {len(old_jobs)} old worker jobs")

        except Exception as e:
            logger.error(f"Failed to cleanup old jobs: {e}")
            db.session.rollback()

    def get_upcoming_meetings(self) -> List[Dict]:
        """Get list of upcoming meetings"""
        try:
            from app import app
            with app.app_context():
                meetings = Meeting.query.filter(
                    Meeting.start_time >= datetime.utcnow(),
                    Meeting.status != 'cancelled'
                ).order_by(Meeting.start_time.asc()).limit(20).all()

                result = []
                for meeting in meetings:
                    # Get worker job status if exists
                    worker_job = WorkerJob.query.filter_by(meeting_id=meeting.id).first()

                    result.append({
                        'id': meeting.id,
                        'title': meeting.title,
                        'start_time': meeting.start_time.isoformat(),
                        'end_time': meeting.end_time.isoformat(),
                        'platform': meeting.platform,
                        'meeting_url': meeting.meeting_url,
                        'organizer': meeting.organizer,
                        'attendees': meeting.attendees,
                        'status': meeting.status,
                        'worker_status': worker_job.status if worker_job else 'not_scheduled'
                })

                return result

        except Exception as e:
            logger.error(f"Failed to get upcoming meetings: {e}")
            return []
