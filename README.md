# AI Meeting Notetaker

A self-hosted meeting notetaker: it reads your Google/Outlook calendar, sends a browser bot into your
Zoom, Teams and Google Meet calls, records the audio, and produces a transcript (with speaker labels)
plus an AI summary with key points and action items. You can also upload any recording to transcribe it.

## Quick start

```bash
git clone https://github.com/varunvd/AI-Note-Taker.git
cd AI-Note-Taker
cp .env.example .env.local        # then add at least ASSEMBLYAI_API_KEY or OPENAI_API_KEY
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:5001. The dashboard lists anything that still needs configuring.

With Docker (includes Chromium, a virtual display and a virtual sound card, so the bot can record):

```bash
cp .env.example .env.local        # add your keys
docker compose up --build
```

Data (SQLite database and recordings) is stored in `./data`.

## What needs which key

| Feature | Needs |
|---|---|
| Upload a recording → transcript | `ASSEMBLYAI_API_KEY` (speaker labels) or `OPENAI_API_KEY` |
| AI summary, key points, action items | `OPENAI_API_KEY` |
| See meetings from your calendar | Google and/or Microsoft OAuth app (below) |
| Bot joins and records meetings | Chrome + chromedriver, `ffmpeg`, and an audio capture device (below) |

### Calendar OAuth

**Google:** in Google Cloud Console create an OAuth client of type *Web application*, enable the
Google Calendar API, and add the redirect URI `http://localhost:5001/api/calendar/callback/google`.
Put the ID/secret in `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`.

**Microsoft:** register an app in Entra ID (Azure AD) with a *Web* redirect URI
`http://localhost:5001/api/calendar/callback/outlook` and delegated permissions
`Calendars.Read`, `User.Read`, `offline_access`. Put the ID/secret in `MICROSOFT_CLIENT_ID` / `MICROSOFT_CLIENT_SECRET`.

If you run the app on another host or port, set `PUBLIC_BASE_URL` and register the matching redirect URIs.

### Audio capture

The bot plays the meeting audio through its browser; `ffmpeg` records that audio from the device named by
`RECORDING_AUDIO_INPUT` (`<ffmpeg input format>:<device>`).

* **Docker:** already configured (`pulse:meetbot.monitor`), nothing to do.
* **macOS:** `brew install ffmpeg blackhole-2ch`, set your Mac's sound output (or a Multi-Output Device) to
  BlackHole, and set `RECORDING_AUDIO_INPUT=avfoundation::BlackHole 2ch`.
* **Linux:** create a PulseAudio null sink as in `docker/entrypoint.sh` and use `pulse:<sink>.monitor`.

If capture isn't configured the bot will not join (the job fails with a message saying what's missing),
and uploading recordings still works.

## How it works

* **Scheduler** – syncs connected calendars every 5 minutes (and right after connecting), stores meetings
  for the next 7 days with times normalized to UTC, and queues a bot job 2 minutes before each meeting that
  has a Zoom/Teams/Meet link. Declined and cancelled events are skipped.
* **Worker** – claims due jobs (up to `MAX_CONCURRENT_JOBS` at once), joins as "AI Meeting Notetaker"
  (waiting in the lobby until admitted), records until the meeting ends, then transcribes and summarizes.
  Failed jobs are retried while the meeting is still running; jobs interrupted by a restart are recovered.
* **Web UI** – dashboard, upcoming meetings (send/cancel the bot per meeting), transcripts with summary,
  action items, copy/download as Markdown, and recording upload.

Joining meetings relies on browser automation of the Zoom/Teams/Meet web clients, which change often.
Some organizations block guests or bots; the host always has to admit the bot.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/health` | health check |
| GET | `/api/config` | which integrations are configured |
| GET | `/api/calendar/connect/<google\|outlook>` | start OAuth (returns `auth_url`) |
| GET | `/api/calendars` · DELETE `/api/calendars/<id>` | list / disconnect calendars |
| POST | `/api/calendar/sync` | sync calendars now |
| GET | `/api/meetings` | upcoming meetings with bot status |
| POST | `/api/meetings/<id>/schedule` · `/cancel` | send / cancel the bot |
| GET | `/api/workers/status` · `/api/jobs` | worker status, recent jobs |
| POST | `/api/recordings` | upload audio/video (`file`, optional `title`, `meeting_id`) |
| GET | `/api/transcripts` · `/api/transcripts/<meeting_id>` | list / get transcript + summary |
| DELETE | `/api/transcripts/<meeting_id>` | delete transcript, summary and recording |

## Security

* The app listens on `127.0.0.1` by default. If you expose it (`HOST=0.0.0.0`), set `APP_PASSWORD`
  (HTTP basic auth) and put it behind HTTPS — it stores calendar tokens and meeting recordings.
* OAuth uses a `state` parameter to prevent login CSRF, and only requests read-only calendar access.
* Get consent from participants before recording; laws differ by location.

## Development

```bash
pip install -r requirements-dev.txt
pytest
```
