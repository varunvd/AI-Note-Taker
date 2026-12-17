"""
AI Meeting Notetaker - Flask application.

Run with:  python app.py
"""
import hmac
import os
import secrets

from dotenv import load_dotenv

# .env.local overrides .env; real environment variables override both
load_dotenv('.env.local')
load_dotenv('.env')

from flask import Flask, jsonify, redirect, render_template, request, session, Response
from flask_cors import CORS

from database.models import db, init_db, CalendarConnection
from providers.calendar_provider import CalendarProviderFactory
from providers.transcription_provider import TranscriptionProvider
from providers.ai_summary_provider import AISummaryProvider
from services.scheduler_service import SchedulerService
from services.worker_service import WorkerService
from utils.audio_recorder import AudioRecorder
from utils.logger import setup_logger
from utils.timeutil import utcnow, iso_utc

logger = setup_logger()

ALLOWED_UPLOAD_EXTENSIONS = {'.wav', '.mp3', '.m4a', '.mp4', '.webm', '.ogg', '.flac', '.aac', '.mov', '.mpeg', '.mpga'}


def create_app(start_services: bool = True, config: dict = None) -> Flask:
    app = Flask(__name__, template_folder='frontend/templates', static_folder='frontend/static')

    secret = os.getenv('SECRET_KEY')
    if not secret or secret.startswith('your-'):
        secret = secrets.token_hex(32)
        logger.warning("SECRET_KEY not set; using a random one (OAuth logins won't survive restarts)")
    app.config.update(
        SECRET_KEY=secret,
        SQLALCHEMY_DATABASE_URI=os.getenv('DATABASE_URL', 'sqlite:///meeting_notetaker.db'),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={'connect_args': {'check_same_thread': False, 'timeout': 30}}
        if os.getenv('DATABASE_URL', 'sqlite').startswith('sqlite') else {},
        MAX_CONTENT_LENGTH=int(os.getenv('MAX_UPLOAD_MB', '1024')) * 1024 * 1024,
        RECORDINGS_DIR=os.path.abspath(os.getenv('RECORDINGS_DIR', 'recordings')),
    )
    if config:
        app.config.update(config)

    if os.getenv('CORS_ORIGINS'):
        CORS(app, origins=os.getenv('CORS_ORIGINS').split(','))

    db.init_app(app)
    with app.app_context():
        init_db()

    app.scheduler_service = SchedulerService(app)
    app.worker_service = WorkerService(app, app.config['RECORDINGS_DIR'])
    if start_services:
        app.scheduler_service.start()
        app.worker_service.start()

    register_routes(app)
    return app


def register_routes(app: Flask):
    scheduler = app.scheduler_service
    worker = app.worker_service

    # -------------------------------------------------------------- optional password
    app_password = os.getenv('APP_PASSWORD')

    @app.before_request
    def require_password():
        if not app_password or request.path in ('/api/health',) or request.path.startswith('/api/calendar/callback'):
            return None
        auth = request.authorization
        if auth and hmac.compare_digest(auth.password or '', app_password):
            return None
        return Response('Login required', 401, {'WWW-Authenticate': 'Basic realm="AI Meeting Notetaker"'})

    @app.errorhandler(413)
    def too_large(_e):
        return jsonify({'error': f"File too large (limit {app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB)"}), 413

    # -------------------------------------------------------------- pages / status
    @app.route('/')
    def index():
        return render_template('index.html')

    @app.route('/api/health')
    def health():
        return jsonify({
            'status': 'healthy',
            'timestamp': iso_utc(utcnow()),
            'services': {
                'scheduler': 'running' if scheduler.is_running else 'stopped',
                'worker': 'running' if worker.is_running else 'stopped',
            },
        })

    @app.route('/api/config')
    def config_status():
        """What's configured, so the UI can tell the user what's missing."""
        return jsonify({
            'calendars': {
                name: CalendarProviderFactory.create_provider(name).is_configured()
                for name in ('google', 'outlook')
            },
            'transcription': TranscriptionProvider().is_configured(),
            'summaries': AISummaryProvider().is_configured(),
            'recording': AudioRecorder.status(),
        })

    # -------------------------------------------------------------- calendars
    @app.route('/api/calendar/connect/<provider>')
    def connect_calendar(provider):
        if provider not in ('google', 'outlook'):
            return jsonify({'error': 'Unsupported provider'}), 400
        instance = CalendarProviderFactory.create_provider(provider)
        if not instance.is_configured():
            env = 'GOOGLE' if provider == 'google' else 'MICROSOFT'
            return jsonify({'error': f'{provider.title()} is not configured: set {env}_CLIENT_ID and '
                                     f'{env}_CLIENT_SECRET in .env.local and restart'}), 400
        state = secrets.token_urlsafe(24)
        session['oauth_state'] = state
        session['oauth_provider'] = provider
        return jsonify({'auth_url': scheduler.get_auth_url(provider, state=state)})

    @app.route('/api/calendar/callback/<provider>')
    def calendar_callback(provider):
        if request.args.get('error'):
            return redirect(f"/?error={request.args['error']}")
        code = request.args.get('code')
        expected_state = session.pop('oauth_state', None)
        if not code:
            return redirect('/?error=missing_code')
        if not expected_state or not hmac.compare_digest(expected_state, request.args.get('state', '')):
            return redirect('/?error=invalid_state')
        try:
            credentials = CalendarProviderFactory.create_provider(provider).exchange_code_for_tokens(code)
        except Exception as e:
            logger.exception(f"OAuth token exchange failed: {e}")
            credentials = None
        if not credentials:
            return redirect('/?error=token_exchange_failed')
        if not credentials.get('email'):
            return redirect('/?error=email_not_found')
        if not scheduler.store_credentials(provider, credentials):
            return redirect('/?error=connection_failed')
        return redirect(f'/?connected={provider}')

    @app.route('/api/calendars')
    def get_calendars():
        return jsonify([{
            'id': c.id,
            'provider': c.provider,
            'email': c.email,
            'status': c.status,
            'last_sync': iso_utc(c.last_sync),
            'connected_at': iso_utc(c.created_at),
        } for c in CalendarConnection.query.order_by(CalendarConnection.created_at).all()])

    @app.route('/api/calendars/<int:connection_id>', methods=['DELETE'])
    def delete_calendar(connection_id):
        if not scheduler.disconnect(connection_id):
            return jsonify({'error': 'Not found'}), 404
        return jsonify({'success': True})

    @app.route('/api/calendar/sync', methods=['POST'])
    def sync_now():
        scheduler.sync_all_calendars()
        scheduler.schedule_upcoming_meetings()
        return jsonify({'success': True})

    # -------------------------------------------------------------- meetings & jobs
    @app.route('/api/meetings')
    def get_meetings():
        return jsonify(scheduler.get_upcoming_meetings())

    @app.route('/api/meetings/<meeting_id>/schedule', methods=['POST'])
    def schedule_meeting(meeting_id):
        result = worker.schedule_for_meeting(meeting_id)
        return jsonify(result), (200 if result['success'] else 400)

    @app.route('/api/meetings/<meeting_id>/cancel', methods=['POST'])
    def cancel_meeting(meeting_id):
        result = worker.cancel_for_meeting(meeting_id)
        return jsonify(result), (200 if result['success'] else 400)

    @app.route('/api/workers/status')
    def get_worker_status():
        return jsonify(worker.get_status())

    @app.route('/api/jobs')
    def get_jobs():
        return jsonify(worker.recent_jobs())

    # -------------------------------------------------------------- recordings & transcripts
    @app.route('/api/recordings', methods=['POST'])
    def upload_recording():
        file = request.files.get('file')
        if not file or not file.filename:
            return jsonify({'error': 'Choose an audio or video file to upload'}), 400
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            return jsonify({'error': f'Unsupported file type {ext or "(none)"}; use one of '
                                     f'{", ".join(sorted(ALLOWED_UPLOAD_EXTENSIONS))}'}), 400
        if not TranscriptionProvider().is_configured():
            return jsonify({'error': 'No transcription service configured: set ASSEMBLYAI_API_KEY or '
                                     'OPENAI_API_KEY in .env.local and restart'}), 400
        title = (request.form.get('title') or '').strip() or os.path.splitext(file.filename)[0]
        try:
            result = worker.enqueue_upload(title, file, request.form.get('meeting_id') or None)
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        return jsonify({'success': True, **result}), 202

    @app.route('/api/transcripts')
    def list_transcripts():
        return jsonify(worker.list_transcripts())

    @app.route('/api/transcripts/<meeting_id>')
    def get_transcript(meeting_id):
        transcript = worker.get_transcript(meeting_id)
        if not transcript:
            return jsonify({'error': 'Transcript not found'}), 404
        return jsonify(transcript)

    @app.route('/api/transcripts/<meeting_id>', methods=['DELETE'])
    def delete_transcript(meeting_id):
        try:
            if not worker.delete_meeting_data(meeting_id):
                return jsonify({'error': 'Not found'}), 404
        except ValueError as e:
            return jsonify({'error': str(e)}), 409
        return jsonify({'success': True})


def main():
    debug = os.getenv('FLASK_DEBUG', '').lower() in ('1', 'true') or os.getenv('FLASK_ENV') == 'development'
    # With the debug reloader, the parent process only watches files; start the
    # background services in the child only, otherwise every job runs twice.
    is_reloader_parent = debug and os.environ.get('WERKZEUG_RUN_MAIN') != 'true'
    app = create_app(start_services=not is_reloader_parent)

    host = os.getenv('HOST', '127.0.0.1')
    port = int(os.getenv('PORT', '5001'))
    ssl_context = 'adhoc' if os.getenv('USE_SSL', 'false').lower() == 'true' else None
    scheme = 'https' if ssl_context else 'http'
    logger.info(f"AI Meeting Notetaker on {scheme}://{'localhost' if host in ('0.0.0.0', '127.0.0.1') else host}:{port}")
    app.run(host=host, port=port, debug=debug, threaded=True, ssl_context=ssl_context)


if __name__ == '__main__':
    main()
