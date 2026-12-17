import io
import os
import sqlite3
import wave
from datetime import timedelta

from database.models import db, Meeting, WorkerJob, User, CalendarConnection, MeetingSummary
from utils.timeutil import utcnow, parse_event_time


def fake_wav(path):
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b'\x00\x00' * 16000)
    return str(path)


class FakeTranscriber:
    def __init__(self, result=None):
        self.result = result if result is not None else {
            'transcript': 'Alice: ship it friday. Bob: ok.',
            'confidence_score': 0.9, 'language': 'en',
            'utterances': [{'speaker': 'Speaker A', 'start': 0, 'end': 2, 'text': 'ship it friday'},
                           {'speaker': 'Speaker B', 'start': 2, 'end': 3, 'text': 'ok'}],
        }
        self.calls = 0

    def is_configured(self):
        return True

    def transcribe_audio(self, path):
        self.calls += 1
        assert os.path.exists(path)
        return self.result


class FakeSummarizer:
    def __init__(self):
        self.seen = None

    def is_configured(self):
        return True

    def generate_summary(self, transcript, meeting_title, participants):
        self.seen = transcript
        return {'summary': 'Agreed to ship Friday.', 'key_points': ['ship Friday'],
                'action_items': [{'task': 'Ship', 'owner': 'Alice', 'due': 'Friday'}],
                'participants': ['Alice', 'Bob'], 'sentiment': 'positive'}


class FakePlatform:
    def __init__(self, tmp_path, join_ok=True):
        self.tmp_path, self.join_ok, self.left = tmp_path, join_ok, False

    def request_join(self):
        return {'success': self.join_ok, 'error': None if self.join_ok else 'host denied'}

    def start_recording(self, output_path):
        self.output = fake_wav(output_path)

    def is_meeting_ended(self):
        return True

    def stop_recording(self):
        return self.output

    def leave_meeting(self):
        self.left = True


def run_queue(app):
    """Claim due jobs and wait for their threads to finish."""
    worker = app.worker_service
    worker.is_running = True
    worker._stop_event.set()            # don't sleep inside the recording loop
    worker._claim_due_jobs()
    for info in list(worker.current_jobs.values()):
        info['thread'].join(timeout=10)


def add_meeting(app, **kw):
    now = utcnow()
    with app.app_context():
        m = Meeting(id=kw.get('id', 'm1'), title='Standup', start_time=now - timedelta(minutes=1),
                    end_time=now + timedelta(minutes=30), platform='meet',
                    meeting_url='https://meet.google.com/abc-defg-hij')
        db.session.add(m)
        db.session.commit()
        return m.id


def test_meeting_job_status_is_persisted_end_to_end(app, client, tmp_path):
    """Regression: job status used to stay 'assigned' forever (cross-session updates were lost)."""
    worker = app.worker_service
    worker.transcription_provider = FakeTranscriber()
    worker.ai_summary_provider = summarizer = FakeSummarizer()
    platform = FakePlatform(tmp_path)
    worker.platform_factory.create_platform = lambda *a: platform

    mid = add_meeting(app)
    assert client.post(f'/api/meetings/{mid}/schedule').status_code == 200
    run_queue(app)

    with app.app_context():
        job = WorkerJob.query.one()
        assert job.status == 'completed', job.error_message
        assert db.session.get(Meeting, mid).status == 'completed'
    assert platform.left
    assert 'Speaker A: ship it friday' in summarizer.seen   # speaker labels reach the summarizer

    data = client.get(f'/api/transcripts/{mid}').get_json()
    assert data['summary']['action_items'][0]['owner'] == 'Alice'
    assert data['utterances'][0]['speaker'] == 'Speaker A'
    assert client.get('/api/transcripts').get_json()[0]['meeting_id'] == mid


def test_join_failure_retries_then_records_error(app, tmp_path):
    worker = app.worker_service
    worker.transcription_provider = FakeTranscriber()
    worker.platform_factory.create_platform = lambda *a: FakePlatform(tmp_path, join_ok=False)
    mid = add_meeting(app)
    with app.app_context():
        db.session.add(WorkerJob(meeting_id=mid, scheduled_time=utcnow(), max_retries=1))
        db.session.commit()

    run_queue(app)
    with app.app_context():
        job = WorkerJob.query.one()
        assert job.status == 'pending' and job.retry_count == 1
        assert 'host denied' in job.error_message
        job.scheduled_time = utcnow()
        db.session.commit()

    run_queue(app)
    with app.app_context():
        job = WorkerJob.query.one()
        assert job.status == 'failed' and job.completed_at is not None


def test_multiple_failed_jobs_allowed_and_reschedule(app, client, tmp_path):
    """Regression: UNIQUE(meeting_id, status) made a second failed job crash."""
    mid = add_meeting(app)
    with app.app_context():
        for _ in range(2):
            db.session.add(WorkerJob(meeting_id=mid, scheduled_time=utcnow(), status='failed'))
        db.session.commit()
    res = client.post(f'/api/meetings/{mid}/schedule')
    assert res.status_code == 200
    with app.app_context():
        assert WorkerJob.query.filter_by(status='pending').count() == 1


def test_missing_audio_capture_fails_clearly_without_retry(app, tmp_path):
    from platforms.meeting_platform import GoogleMeetPlatform

    class JoinedMeet(GoogleMeetPlatform):
        def request_join(self):
            self.driver, self.session_id = object(), 'x'
            return {'success': True}

        def leave_meeting(self):
            self.driver = None

    worker = app.worker_service
    worker.transcription_provider = FakeTranscriber()
    worker.platform_factory.create_platform = lambda t, url: JoinedMeet(url)
    mid = add_meeting(app)
    with app.app_context():
        db.session.add(WorkerJob(meeting_id=mid, scheduled_time=utcnow()))
        db.session.commit()
    run_queue(app)
    with app.app_context():
        job = WorkerJob.query.one()
        assert job.status == 'failed'
        assert 'RECORDING_AUDIO_INPUT' in job.error_message or 'ffmpeg' in job.error_message


def test_upload_flow(app, client, tmp_path):
    worker = app.worker_service
    worker.transcription_provider = FakeTranscriber()
    worker.ai_summary_provider = FakeSummarizer()

    with open(fake_wav(tmp_path / 'a.wav'), 'rb') as f:
        audio = f.read()

    # Without a transcription key the API explains what's missing
    res = client.post('/api/recordings', data={'file': (io.BytesIO(audio), 'call.wav')},
                      content_type='multipart/form-data')
    assert res.status_code == 400 and 'ASSEMBLYAI_API_KEY' in res.get_json()['error']

    os.environ['OPENAI_API_KEY'] = 'test'
    try:
        res = client.post('/api/recordings', data={'file': (io.BytesIO(audio), 'call.wav'), 'title': 'Call'},
                          content_type='multipart/form-data')
    finally:
        os.environ['OPENAI_API_KEY'] = ''
    assert res.status_code == 202
    mid = res.get_json()['meeting_id']

    bad = client.post('/api/recordings', data={'file': (io.BytesIO(b'x'), 'notes.txt')},
                      content_type='multipart/form-data')
    assert bad.status_code == 400

    run_queue(app)
    data = client.get(f'/api/transcripts/{mid}').get_json()
    assert data['title'] == 'Call' and data['summary']['summary']
    assert client.get('/api/meetings').get_json() == []        # uploads aren't "upcoming meetings"

    assert client.delete(f'/api/transcripts/{mid}').status_code == 200
    assert client.get(f'/api/transcripts/{mid}').status_code == 404
    with app.app_context():
        assert MeetingSummary.query.count() == 0
    assert not any(p.startswith('upload-') for p in os.listdir(app.config['RECORDINGS_DIR']))


def test_interrupted_jobs_recovered_on_start(app, tmp_path):
    mid = add_meeting(app)
    wav = fake_wav(tmp_path / 'r.wav')
    with app.app_context():
        db.session.add(WorkerJob(meeting_id=mid, scheduled_time=utcnow(), status='transcribing', recording_path=wav))
        db.session.add(WorkerJob(meeting_id=mid, scheduled_time=utcnow(), status='recording'))
        db.session.commit()
    app.worker_service._recover_interrupted_jobs()
    with app.app_context():
        statuses = sorted(j.status for j in WorkerJob.query.all())
    assert statuses == ['failed', 'pending']


def test_calendar_sync_converts_timezones_and_persists_updates(app):
    """Regression: offsets were dropped, and updates to existing meetings were never committed."""
    scheduler = app.scheduler_service
    event = {'id': 'evt1', 'title': 'Planning', 'description': 'v1',
             'start_time': '2030-01-10T10:00:00-08:00', 'end_time': '2030-01-10T11:00:00-08:00',
             'meeting_url': 'https://zoom.us/j/123', 'platform': 'zoom', 'attendees': ['a@x.com']}

    class FakeProvider:
        def get_events(self, start, end):
            return [dict(event)]

    with app.app_context():
        user = User(email='a@x.com')
        db.session.add(user)
        db.session.flush()
        conn = CalendarConnection(user_id=user.id, provider='google', email='a@x.com', access_token='t')
        db.session.add(conn)
        db.session.commit()
    scheduler._provider_for = lambda c: FakeProvider()

    scheduler.sync_all_calendars()
    event.update(title='Planning (renamed)', description='v2')
    scheduler.sync_all_calendars()

    with app.app_context():
        meetings = Meeting.query.all()
        assert len(meetings) == 1                                   # rename didn't duplicate
        m = meetings[0]
        assert m.start_time.hour == 18                              # 10:00 PST == 18:00 UTC
        assert (m.title, m.description) == ('Planning (renamed)', 'v2')


def test_parse_event_time_variants():
    assert parse_event_time('2030-01-10T10:00:00Z').hour == 10
    assert parse_event_time('2030-01-10T10:00:00.1234567Z').microsecond == 123456   # Graph's 7 digits
    assert parse_event_time('2030-01-10T10:00:00+05:30').hour == 4


def test_old_database_is_migrated(tmp_path, monkeypatch):
    db_path = tmp_path / 'old.db'
    con = sqlite3.connect(db_path)
    con.executescript('''
        CREATE TABLE worker_jobs (id INTEGER PRIMARY KEY, meeting_id VARCHAR(255) NOT NULL, worker_id VARCHAR(100),
            status VARCHAR(50), scheduled_time DATETIME NOT NULL, started_at DATETIME, completed_at DATETIME,
            error_message TEXT, retry_count INTEGER, max_retries INTEGER, created_at DATETIME, updated_at DATETIME,
            CONSTRAINT unique_meeting_status UNIQUE (meeting_id, status));
        INSERT INTO worker_jobs (meeting_id, status, scheduled_time) VALUES ('m', 'failed', '2030-01-01 00:00:00');
    ''')
    con.commit()
    con.close()
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{db_path}')
    monkeypatch.setenv('RECORDINGS_DIR', str(tmp_path / 'rec'))
    from app import create_app
    app = create_app(start_services=False)
    with app.app_context():
        db.session.add(WorkerJob(meeting_id='m', status='failed', scheduled_time=utcnow()))
        db.session.commit()
        assert WorkerJob.query.count() == 2
        db.engine.dispose()


def test_oauth_requires_config_and_state(client, monkeypatch):
    res = client.get('/api/calendar/connect/google')
    assert res.status_code == 400 and 'GOOGLE_CLIENT_ID' in res.get_json()['error']

    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'id')
    monkeypatch.setenv('GOOGLE_CLIENT_SECRET', 'secret')
    url = client.get('/api/calendar/connect/google').get_json()['auth_url']
    assert 'state=' in url and 'redirect_uri=http%3A%2F%2Flocalhost' in url

    res = client.get('/api/calendar/callback/google?code=abc&state=forged')
    assert res.status_code == 302 and 'invalid_state' in res.headers['Location']


def test_app_password(app, monkeypatch):
    monkeypatch.setenv('APP_PASSWORD', 'pw')
    from app import create_app
    protected = create_app(start_services=False).test_client()
    assert protected.get('/api/meetings').status_code == 401
    assert protected.get('/api/health').status_code == 200
    assert protected.get('/api/meetings', auth=('x', 'pw')).status_code == 200
