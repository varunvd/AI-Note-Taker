"""
AI Meeting Notetaker - Main Application
Flask-based microservices for calendar integration and meeting transcription
"""
import os
import sys
from flask import Flask, render_template, jsonify, request, redirect, url_for
from flask_cors import CORS
from dotenv import load_dotenv
import threading
import time
from datetime import datetime, timedelta

# Load environment variables
load_dotenv('.env.local')

# Import our services
from services.scheduler_service import SchedulerService
from services.worker_service import WorkerService
from database.models import db, init_db
from utils.logger import setup_logger

# Initialize Flask app
app = Flask(__name__, template_folder='frontend/templates', static_folder='frontend/static')
CORS(app)

# Configuration
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'dev-secret-key-change-in-production')
app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv('DATABASE_URL', 'sqlite:///meeting_notetaker.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Initialize database
db.init_app(app)

# Initialize logger
logger = setup_logger()

# Initialize services
scheduler_service = None
worker_service = None

@app.route('/')
def index():
    """Main dashboard"""
    return render_template('index.html')

@app.route('/api/health')
def health():
    """Health check endpoint"""
    return jsonify({
        'status': 'healthy',
        'timestamp': datetime.utcnow().isoformat(),
        'services': {
            'scheduler': 'running' if scheduler_service and scheduler_service.is_running else 'stopped',
            'worker': 'running' if worker_service and worker_service.is_running else 'stopped'
        }
    })

@app.route('/api/calendar/connect/<provider>')
def connect_calendar(provider):
    """Initiate OAuth flow for calendar provider"""
    if provider not in ['google', 'outlook']:
        return jsonify({'error': 'Unsupported provider'}), 400

    if scheduler_service:
        auth_url = scheduler_service.get_auth_url(provider)
        return jsonify({'auth_url': auth_url})

    return jsonify({'error': 'Scheduler service not available'}), 503

@app.route('/api/calendar/callback/<provider>')
def calendar_callback(provider):
    """Handle OAuth callback"""
    code = request.args.get('code')
    if not code:
        return jsonify({'error': 'Authorization code required'}), 400

    if scheduler_service:
        # Get user email from the OAuth provider
        try:
            from providers.calendar_provider import CalendarProviderFactory
            provider_factory = CalendarProviderFactory()
            provider_instance = provider_factory.create_provider(provider)
            credentials = provider_instance.exchange_code_for_tokens(code)
            
            if credentials and credentials.get('email'):
                user_email = credentials['email']
                # Pass the credentials directly instead of the code
                success = scheduler_service.handle_oauth_callback_with_credentials(provider, credentials, user_email)
                if success:
                    return redirect(url_for('index', status='connected'))
                else:
                    return redirect(url_for('index', error='connection_failed'))
            else:
                logger.error("Failed to get user email from OAuth provider")
                return redirect(url_for('index', error='email_not_found'))
        except Exception as e:
            logger.error(f"Error in OAuth callback: {e}")
            return redirect(url_for('index', error='callback_error'))

    return jsonify({'error': 'Service unavailable'}), 503

@app.route('/api/calendars')
def get_calendars():
    """Get connected calendars"""
    try:
        from database.models import CalendarConnection
        
        connections = CalendarConnection.query.all()
        calendars = []
        
        for connection in connections:
            calendars.append({
                'id': connection.id,
                'provider': connection.provider,
                'email': connection.email,
                'connected_at': connection.created_at.isoformat()
            })
        
        return jsonify(calendars)
    except Exception as e:
        logger.error(f"Error getting calendars: {e}")
        return jsonify([])

@app.route('/api/meetings')
def get_meetings():
    """Get upcoming meetings"""
    if scheduler_service:
        meetings = scheduler_service.get_upcoming_meetings()
        return jsonify(meetings)

    return jsonify([])

@app.route('/api/meetings/<meeting_id>/schedule', methods=['POST'])
def schedule_meeting(meeting_id):
    """Schedule a worker for a meeting"""
    if worker_service:
        success = worker_service.schedule_for_meeting(meeting_id)
        return jsonify({'success': success})

    return jsonify({'success': False, 'error': 'Worker service unavailable'})

@app.route('/api/workers/status')
def get_worker_status():
    """Get current worker status"""
    if worker_service:
        status = worker_service.get_status()
        return jsonify(status)

    return jsonify({'workers': [], 'queue_length': 0})

@app.route('/api/transcripts/<meeting_id>')
def get_transcript(meeting_id):
    """Get meeting transcript"""
    if worker_service:
        transcript = worker_service.get_transcript(meeting_id)
        if transcript:
            return jsonify(transcript)

    return jsonify({'error': 'Transcript not found'}), 404

def start_background_services():
    """Start scheduler and worker services in background"""
    global scheduler_service, worker_service

    logger.info("Starting background services...")

    try:
        # Initialize services
        scheduler_service = SchedulerService()
        worker_service = WorkerService()

        # Start services in separate threads
        scheduler_thread = threading.Thread(target=scheduler_service.start, daemon=True)
        worker_thread = threading.Thread(target=worker_service.start, daemon=True)

        scheduler_thread.start()
        worker_thread.start()

        logger.info("Background services started successfully")

    except Exception as e:
        logger.error(f"Failed to start background services: {e}")

def create_app():
    """Application factory"""
    with app.app_context():
        # Initialize database
        init_db()

        # Start background services
        start_background_services()

    return app

def generate_ssl_cert():
    """Generate self-signed SSL certificate for localhost"""
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        import datetime
        import tempfile
        import ipaddress
        
        # Generate private key
        private_key = rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        )
        
        # Generate certificate
        subject = issuer = x509.Name([
            x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
            x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "CA"),
            x509.NameAttribute(NameOID.LOCALITY_NAME, "San Francisco"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "AI Meeting Notetaker"),
            x509.NameAttribute(NameOID.COMMON_NAME, "localhost"),
        ])
        
        cert = x509.CertificateBuilder().subject_name(
            subject
        ).issuer_name(
            issuer
        ).public_key(
            private_key.public_key()
        ).serial_number(
            x509.random_serial_number()
        ).not_valid_before(
            datetime.datetime.utcnow()
        ).not_valid_after(
            datetime.datetime.utcnow() + datetime.timedelta(days=365)
        ).add_extension(
            x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
            ]),
            critical=False,
        ).sign(private_key, hashes.SHA256())
        
        # Save certificate and key to temporary files
        cert_file = tempfile.NamedTemporaryFile(delete=False, suffix='.crt')
        key_file = tempfile.NamedTemporaryFile(delete=False, suffix='.key')
        
        cert_file.write(cert.public_bytes(serialization.Encoding.PEM))
        key_file.write(private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption()
        ))
        
        cert_file.close()
        key_file.close()
        
        return cert_file.name, key_file.name
        
    except ImportError:
        print("❌ cryptography library not found. Installing...")
        import subprocess
        subprocess.check_call(["pip", "install", "cryptography"])
        return generate_ssl_cert()

if __name__ == '__main__':
    app = create_app()

    # Run the application
    port = int(os.getenv('PORT', 5000))
    debug = os.getenv('FLASK_ENV') == 'development'
    use_ssl = os.getenv('USE_SSL', 'true').lower() == 'true'

    if use_ssl:
        logger.info(f"🔒 Starting AI Meeting Notetaker with SSL on port {port}")
        logger.info("⚠️  You may see a security warning in your browser - this is normal for self-signed certificates")
        logger.info("   Click 'Advanced' and 'Proceed to localhost (unsafe)' to continue")
        
        cert_file, key_file = generate_ssl_cert()
        
        import ssl
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_file, key_file)
        
        app.run(host='0.0.0.0', port=port, debug=debug, threaded=True, ssl_context=context)
    else:
        logger.info(f"Starting AI Meeting Notetaker on port {port}")
        app.run(host='0.0.0.0', port=port, debug=debug, threaded=True)
