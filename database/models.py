"""
Database models for AI Meeting Notetaker
"""
import json
import logging

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text

from utils.timeutil import utcnow

logger = logging.getLogger('ai_meeting_notetaker')

db = SQLAlchemy()

class User(db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    calendar_connections = db.relationship('CalendarConnection', backref='user', lazy=True, cascade='all, delete-orphan')

class CalendarConnection(db.Model):
    __tablename__ = 'calendar_connections'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    provider = db.Column(db.String(50), nullable=False)  # 'google', 'outlook'
    email = db.Column(db.String(255), nullable=False)
    access_token = db.Column(db.Text, nullable=False)
    refresh_token = db.Column(db.Text)
    expires_at = db.Column(db.DateTime)
    status = db.Column(db.String(20), default='active')  # 'active', 'expired', 'revoked'
    last_sync = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (db.UniqueConstraint('user_id', 'provider', 'email'),)

class Meeting(db.Model):
    __tablename__ = 'meetings'

    id = db.Column(db.String(255), primary_key=True)
    title = db.Column(db.String(500), nullable=False)
    description = db.Column(db.Text)
    start_time = db.Column(db.DateTime, nullable=False)
    end_time = db.Column(db.DateTime, nullable=False)
    platform = db.Column(db.String(50))  # 'zoom', 'teams', 'meet', 'upload', 'other'
    meeting_url = db.Column(db.Text)
    organizer = db.Column(db.String(255))
    attendees_json = db.Column(db.Text)  # JSON array of attendees
    status = db.Column(db.String(50), default='scheduled')  # 'scheduled', 'in_progress', 'completed', 'cancelled'
    is_processed = db.Column(db.Boolean, default=False)
    calendar_connection_id = db.Column(db.Integer, db.ForeignKey('calendar_connections.id'))
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    worker_jobs = db.relationship('WorkerJob', backref='meeting', lazy=True, cascade='all, delete-orphan')
    transcriptions = db.relationship('Transcription', backref='meeting', lazy=True, cascade='all, delete-orphan')

    @property
    def attendees(self):
        """Get attendees as Python list"""
        if self.attendees_json:
            return json.loads(self.attendees_json)
        return []

    @attendees.setter
    def attendees(self, value):
        """Set attendees from Python list"""
        self.attendees_json = json.dumps(value) if value else None

class WorkerJob(db.Model):
    __tablename__ = 'worker_jobs'

    id = db.Column(db.Integer, primary_key=True)
    meeting_id = db.Column(db.String(255), db.ForeignKey('meetings.id'), nullable=False)
    worker_id = db.Column(db.String(100))
    status = db.Column(db.String(50), default='pending', index=True)  # 'pending', 'assigned', 'joining', 'recording', 'transcribing', 'summarizing', 'completed', 'failed'
    scheduled_time = db.Column(db.DateTime, nullable=False)
    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)
    error_message = db.Column(db.Text)
    retry_count = db.Column(db.Integer, default=0)
    max_retries = db.Column(db.Integer, default=3)
    recording_path = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    # NOTE: the old UniqueConstraint(meeting_id, status) was removed: it made it
    # impossible to have two failed/completed jobs for one meeting, so retries
    # and re-scheduling crashed with IntegrityError.

class Transcription(db.Model):
    __tablename__ = 'transcriptions'

    id = db.Column(db.Integer, primary_key=True)
    meeting_id = db.Column(db.String(255), db.ForeignKey('meetings.id'), nullable=False)
    worker_job_id = db.Column(db.Integer, db.ForeignKey('worker_jobs.id'))
    transcript = db.Column(db.Text, nullable=False)
    confidence_score = db.Column(db.Float)
    language = db.Column(db.String(10), default='en')
    speaker_labels_json = db.Column(db.Text)  # JSON for speaker diarization
    created_at = db.Column(db.DateTime, default=utcnow)

    @property
    def speaker_labels(self):
        """Get speaker labels as Python dict"""
        if self.speaker_labels_json:
            return json.loads(self.speaker_labels_json)
        return {}

    @speaker_labels.setter
    def speaker_labels(self, value):
        """Set speaker labels from Python dict"""
        self.speaker_labels_json = json.dumps(value) if value else None

class MeetingSummary(db.Model):
    __tablename__ = 'meeting_summaries'

    id = db.Column(db.Integer, primary_key=True)
    meeting_id = db.Column(db.String(255), db.ForeignKey('meetings.id'), nullable=False)
    transcription_id = db.Column(db.Integer, db.ForeignKey('transcriptions.id'))
    summary = db.Column(db.Text, nullable=False)
    key_points_json = db.Column(db.Text)  # JSON array
    action_items_json = db.Column(db.Text)  # JSON array
    participants_json = db.Column(db.Text)  # JSON array
    sentiment = db.Column(db.String(20))  # 'positive', 'neutral', 'negative'
    created_at = db.Column(db.DateTime, default=utcnow)

    @property
    def key_points(self):
        if self.key_points_json:
            return json.loads(self.key_points_json)
        return []

    @key_points.setter
    def key_points(self, value):
        self.key_points_json = json.dumps(value) if value else None

    @property
    def action_items(self):
        if self.action_items_json:
            return json.loads(self.action_items_json)
        return []

    @action_items.setter
    def action_items(self, value):
        self.action_items_json = json.dumps(value) if value else None

    @property
    def participants(self):
        if self.participants_json:
            return json.loads(self.participants_json)
        return []

    @participants.setter
    def participants(self, value):
        self.participants_json = json.dumps(value) if value else None

def _migrate_sqlite_worker_jobs():
    """
    Older databases created worker_jobs with UNIQUE(meeting_id, status) and
    without recording_path. SQLite cannot drop constraints, so rebuild the
    table once if needed.
    """
    engine = db.engine
    if engine.dialect.name != 'sqlite':
        return
    insp = inspect(engine)
    if 'worker_jobs' not in insp.get_table_names():
        return
    columns = {c['name'] for c in insp.get_columns('worker_jobs')}
    has_bad_constraint = any(
        set(u['column_names']) == {'meeting_id', 'status'}
        for u in insp.get_unique_constraints('worker_jobs')
    )
    if not has_bad_constraint and 'recording_path' in columns:
        return

    logger.info("Migrating worker_jobs table to the new schema...")
    keep = [c for c in columns if c in WorkerJob.__table__.columns]
    col_list = ', '.join(keep)
    with engine.begin() as conn:
        conn.execute(text('ALTER TABLE worker_jobs RENAME TO worker_jobs_old'))
        WorkerJob.__table__.create(conn)
        conn.execute(text(f'INSERT INTO worker_jobs ({col_list}) SELECT {col_list} FROM worker_jobs_old'))
        conn.execute(text('DROP TABLE worker_jobs_old'))


def init_db():
    """Initialize database tables (and run tiny in-place migrations)."""
    if db.engine.dialect.name == 'sqlite':
        # WAL lets the web server read while background workers write
        with db.engine.connect() as conn:
            conn.exec_driver_sql('PRAGMA journal_mode=WAL')
    _migrate_sqlite_worker_jobs()
    db.create_all()
    logger.info("Database ready")
