import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Keep tests hermetic: no real keys, no audio device
for var in ('ASSEMBLYAI_API_KEY', 'OPENAI_API_KEY', 'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET',
            'MICROSOFT_CLIENT_ID', 'MICROSOFT_CLIENT_SECRET', 'RECORDING_AUDIO_INPUT', 'APP_PASSWORD',
            'LOG_FILE'):
    os.environ[var] = ''


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv('RECORDINGS_DIR', str(tmp_path / 'recordings'))
    from app import create_app
    application = create_app(start_services=False)
    application.config['TESTING'] = True
    yield application
    from database.models import db
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def client(app):
    return app.test_client()
