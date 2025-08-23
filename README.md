# AI Meeting Notetaker - Python Flask Implementation

A complete AI-powered meeting notetaker that automatically joins meetings, transcribes conversations, and generates intelligent summaries.

## Features

- 🗓️ **Calendar Integration**: Google Calendar & Outlook support with OAuth
- 🤖 **Smart Meeting Workers**: Automatically join Zoom, Teams, Google Meet
- 📝 **Real-time Transcription**: High-accuracy speech-to-text
- 🧠 **AI Summaries**: Generate meeting summaries and action items
- ⚡ **Auto-scheduling**: 2-minute buffer before meetings
- 🔒 **Privacy First**: Permission-based joining, read-only calendar access

## Quick Start (5 minutes)

### Option 1: Direct Python Run
```bash
# Clone and setup
git clone <repository-url>
cd ai-meeting-notetaker-python

# Install dependencies
pip install -r requirements.txt

# Copy environment file
cp .env.example .env

# Run the application
python app.py
```

### Option 2: Docker (Recommended)
```bash
# Clone repository
git clone <repository-url>
cd ai-meeting-notetaker-python

# Start with Docker
docker-compose up --build
```

Open http://localhost:5000 in your browser!

## Configuration

### Required Environment Variables (Optional)
```bash
# Calendar APIs (for live integration)
GOOGLE_CLIENT_ID=your_google_client_id
GOOGLE_CLIENT_SECRET=your_google_client_secret

MICROSOFT_CLIENT_ID=your_microsoft_client_id  
MICROSOFT_CLIENT_SECRET=your_microsoft_client_secret

# Transcription Service (for live transcription)
ASSEMBLYAI_API_KEY=your_assemblyai_api_key
OPENAI_API_KEY=your_openai_api_key
```

**Note**: API keys are required for full functionality. The system will not work without proper API configuration.

## How It Works

### 1. Scheduler Service
- Syncs with connected calendars every 5 minutes
- Identifies meetings with video URLs (Zoom, Teams, Meet)
- Schedules workers 2 minutes before meeting start
- Handles meeting deduplication across users

### 2. Worker Service  
- Requests permission to join meetings (doesn't auto-join)
- Captures audio using browser automation
- Transcribes using AssemblyAI or OpenAI Whisper
- Generates AI summaries with key points and action items

### 3. Web Interface
- Real-time dashboard with meeting status
- Calendar connection management
- Transcript viewing with AI summaries
- Worker monitoring and job queue status

## Architecture

```
┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
│   Web Frontend  │────│  Flask Backend  │────│   SQLite DB     │
└─────────────────┘    └─────────────────┘    └─────────────────┘
                               │
                    ┌─────────────────┐
                    │  Background     │
                    │  Services       │
                    │                 │
                    │ • Scheduler     │
                    │ • Worker Pool   │
                    │ • Transcriber   │
                    └─────────────────┘
                               │
                    ┌─────────────────┐
                    │  External APIs  │
                    │                 │
                    │ • Google Cal    │
                    │ • Outlook       │
                    │ • AssemblyAI    │
                    │ • OpenAI        │
                    └─────────────────┘
```

## API Endpoints

### Calendar Management
- `GET /api/calendar/connect/<provider>` - Get OAuth URL
- `GET /api/calendar/callback/<provider>` - Handle OAuth callback

### Meeting Management  
- `GET /api/meetings` - List upcoming meetings
- `POST /api/meetings/<id>/schedule` - Schedule worker for meeting

### Worker Management
- `GET /api/workers/status` - Get worker status
- `GET /api/transcripts/<meeting_id>` - Get meeting transcript

### System
- `GET /api/health` - Health check endpoint

## Meeting Platform Support

### Zoom
- Web client joining via Selenium
- Automatic name entry as "AI Meeting Notetaker"  
- Waiting room detection and admission handling
- Audio capture during meeting

### Microsoft Teams
- Browser-based joining
- Camera/microphone disable for privacy
- Lobby waiting and admission logic
- Meeting recording capabilities

### Google Meet
- Direct web joining
- Permission-based entry
- Audio stream capture
- Meeting end detection

## Transcription & AI

### Transcription Services
1. **AssemblyAI** (Primary)
   - Speaker diarization
   - High accuracy transcription  
   - Sentiment analysis

2. **OpenAI Whisper** (Secondary)
   - Reliable speech-to-text
   - Multi-language support

3. **No Fallback** 
   - API keys required for transcription

### AI Summary Generation
- Meeting summary generation
- Key points extraction
- Action items identification
- Participant analysis
- Sentiment detection

## Security & Privacy

### Calendar Access
- OAuth 2.0 with read-only scopes
- Secure token storage and refresh
- No sensitive data persistence

### Meeting Joining
- Permission-based joining (never auto-join)
- Clear bot identification
- Graceful handling of join denial
- Automatic cleanup on meeting end

### Data Protection
- Local SQLite database
- Configurable transcript retention
- No external data sharing
- Audit logging

## Scaling & Production

### Performance
- SQLite for small/medium deployments
- Background job processing
- Efficient calendar polling
- Resource cleanup

### Production Setup
```bash
# Use production WSGI server
pip install gunicorn
gunicorn -w 4 -b 0.0.0.0:5000 app:app

# Or with Docker
docker-compose -f docker-compose.prod.yml up
```

### Database Migration
```python
# For production, consider PostgreSQL
DATABASE_URL=postgresql://user:pass@host:5432/meeting_notetaker
```

## Development

### Project Structure
```
ai-meeting-notetaker/
├── app.py                 # Main Flask application
├── requirements.txt       # Python dependencies
├── Dockerfile            # Container configuration
├── services/             # Core business logic
│   ├── scheduler_service.py
│   └── worker_service.py
├── providers/            # External service integrations
│   ├── calendar_provider.py
│   ├── transcription_provider.py
│   └── ai_summary_provider.py
├── platforms/            # Meeting platform handlers
│   └── meeting_platform.py
├── database/             # Database models and schema
│   └── models.py
├── utils/                # Utilities and helpers
│   └── logger.py
└── frontend/             # Web interface templates
    └── templates/
        └── index.html
```

### Adding New Calendar Providers
1. Implement `CalendarProvider` interface
2. Add OAuth flow handling  
3. Register in `CalendarProviderFactory`
4. Update frontend UI

### Adding New Meeting Platforms
1. Extend `MeetingPlatform` base class
2. Implement platform-specific joining logic
3. Add to `MeetingPlatformFactory`
4. Test with platform URLs

## Troubleshooting

### Common Issues

1. **Chrome/ChromeDriver Issues**
   ```bash
   # Install Chrome manually
   sudo apt-get install google-chrome-stable

   # Update ChromeDriver
   pip install --upgrade webdriver-manager
   ```

2. **Calendar Connection Fails**
   - Verify OAuth credentials in `.env`
   - Check redirect URIs in provider console
   - Ensure proper scopes are requested

3. **Meeting Join Fails**  
   - Meeting might require manual admission
   - Check for network connectivity
   - Verify meeting URL format

4. **Transcription Not Working**
   - Verify API keys in environment
   - Check audio file generation
   - Review service quotas/limits

### Logs and Debugging
```bash
# View application logs
tail -f logs/app.log

# Enable debug mode
export FLASK_ENV=development
export LOG_LEVEL=DEBUG

# Docker logs
docker-compose logs -f ai-meeting-notetaker
```

## License

MIT License - see LICENSE file for details.

## Contributing

1. Fork the repository
2. Create a feature branch
3. Add tests for new functionality  
4. Submit a pull request

## Support

For issues and questions:
- Check the troubleshooting section
- Review application logs
- Open a GitHub issue with details

---

**Ready to use!** Just run `python app.py` and visit http://localhost:5000
