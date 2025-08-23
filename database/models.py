"""
Database models for AI Meeting Notetaker
"""
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime
import json

db = SQLAlchemy()

class User(db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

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
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (db.UniqueConstraint('user_id', 'provider', 'email'),)

class Meeting(db.Model):
    __tablename__ = 'meetings'

    id = db.Column(db.String(255), primary_key=True)
    title = db.Column(db.String(500), nullable=False)
    description = db.Column(db.Text)
    start_time = db.Column(db.DateTime, nullable=False)
    end_time = db.Column(db.DateTime, nullable=False)
    platform = db.Column(db.String(50))  # 'zoom', 'teams', 'meet', 'other'
    meeting_url = db.Column(db.Text)
    organizer = db.Column(db.String(255))
    attendees_json = db.Column(db.Text)  # JSON array of attendees
    status = db.Column(db.String(50), default='scheduled')  # 'scheduled', 'in_progress', 'completed', 'cancelled'
    is_processed = db.Column(db.Boolean, default=False)
    calendar_connection_id = db.Column(db.Integer, db.ForeignKey('calendar_connections.id'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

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
    status = db.Column(db.String(50), default='pending')  # 'pending', 'assigned', 'joining', 'recording', 'transcribing', 'completed', 'failed'
    scheduled_time = db.Column(db.DateTime, nullable=False)
    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)
    error_message = db.Column(db.Text)
    retry_count = db.Column(db.Integer, default=0)
    max_retries = db.Column(db.Integer, default=3)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (db.UniqueConstraint('meeting_id', 'status', name='unique_meeting_status'),)

class Transcription(db.Model):
    __tablename__ = 'transcriptions'

    id = db.Column(db.Integer, primary_key=True)
    meeting_id = db.Column(db.String(255), db.ForeignKey('meetings.id'), nullable=False)
    worker_job_id = db.Column(db.Integer, db.ForeignKey('worker_jobs.id'))
    transcript = db.Column(db.Text, nullable=False)
    confidence_score = db.Column(db.Float)
    language = db.Column(db.String(10), default='en')
    speaker_labels_json = db.Column(db.Text)  # JSON for speaker diarization
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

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
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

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

def init_db():
    """Initialize database tables"""
    db.create_all()
    print("Database tables created successfully")
