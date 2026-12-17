"""
Worker Service - joins meetings, records audio, transcribes and summarizes.

Jobs are passed between threads by ID only. Each job thread opens its own
application context (its own DB session) and re-loads rows from it. The
previous implementation handed ORM objects from one session to another, so
status changes (joining/recording/failed/completed) were never saved and jobs
stayed "assigned" forever.
"""
import os
import threading
import time
import uuid
from datetime import timedelta
from typing import Dict, List, Optional

from database.models import db, Meeting, WorkerJob, Transcription, MeetingSummary
from platforms.meeting_platform import MeetingPlatformFactory
from providers.transcription_provider import TranscriptionProvider, format_utterances
from providers.ai_summary_provider import AISummaryProvider
from services.scheduler_service import ACTIVE_JOB_STATUSES, latest_job, create_worker_job
from utils.logger import setup_logger
from utils.timeutil import utcnow, iso_utc

logger = setup_logger()

MAX_CONCURRENT_JOBS = int(os.getenv('MAX_CONCURRENT_JOBS', '3'))
POLL_SECONDS = 5
RECORDING_TAIL_SECONDS = 300        # keep recording up to 5 min past scheduled end
MAX_RECORDING_SECONDS = int(os.getenv('MAX_RECORDING_SECONDS', str(3 * 3600)))


class JobError(Exception):
    """A job failure. retryable=False skips the retry loop (e.g. missing API key)."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class WorkerService:
    def __init__(self, app, recordings_dir: str):
        self.app = app
        self.recordings_dir = recordings_dir
        os.makedirs(recordings_dir, exist_ok=True)
        self.is_running = False
        self.worker_id = f"worker-{uuid.uuid4().hex[:8]}"
        self.platform_factory = MeetingPlatformFactory()
        self.transcription_provider = TranscriptionProvider()
        self.ai_summary_provider = AISummaryProvider()
        self.current_jobs: Dict[int, Dict] = {}
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        if self.is_running:
            return
        logger.info(f"Starting Worker Service: {self.worker_id}")
        self.is_running = True
        self._recover_interrupted_jobs()
        threading.Thread(target=self._job_loop, name='worker-loop', daemon=True).start()

    def stop(self):
        logger.info(f"Stopping Worker Service: {self.worker_id}")
        self.is_running = False
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            infos = list(self.current_jobs.values())
        for info in infos:
            platform = info.get('platform')
            if platform:
                try:
                    platform.leave_meeting()
                except Exception as e:
                    logger.error(f"Error leaving meeting during shutdown: {e}")

    def wake(self):
        """Process the queue now instead of waiting for the next poll."""
        self._wake_event.set()

    def _recover_interrupted_jobs(self):
        """Jobs left mid-flight by a crash/restart would otherwise be stuck forever."""
        with self.app.app_context():
            stuck = WorkerJob.query.filter(
                WorkerJob.status.in_([s for s in ACTIVE_JOB_STATUSES if s != 'pending'])
            ).all()
            for job in stuck:
                if job.recording_path and os.path.exists(job.recording_path):
                    job.status = 'pending'       # we still have the audio: redo transcription
                    job.scheduled_time = utcnow()
                else:
                    job.status = 'failed'
                    job.error_message = 'Interrupted by a server restart'
                    job.completed_at = utcnow()
            if stuck:
                logger.info(f"Recovered {len(stuck)} interrupted job(s)")
            db.session.commit()

    # ------------------------------------------------------------------ queue
    def _job_loop(self):
        while self.is_running:
            try:
                self._claim_due_jobs()
            except Exception as e:
                logger.exception(f"Error in job loop: {e}")
            self._wake_event.wait(POLL_SECONDS)
            self._wake_event.clear()

    def _claim_due_jobs(self):
        with self.app.app_context():
            with self._lock:
                free_slots = MAX_CONCURRENT_JOBS - len(self.current_jobs)
            if free_slots <= 0:
                return
            due = WorkerJob.query.filter(
                WorkerJob.status == 'pending',
                WorkerJob.scheduled_time <= utcnow(),
            ).order_by(WorkerJob.scheduled_time).limit(free_slots).all()

            for job in due:
                # Atomic claim: only one worker can move a job out of 'pending'
                claimed = WorkerJob.query.filter_by(id=job.id, status='pending').update({
                    'status': 'assigned',
                    'worker_id': self.worker_id,
                    'started_at': utcnow(),
                    'error_message': None,
                })
                db.session.commit()
                if not claimed:
                    continue
                thread = threading.Thread(target=self._run_job, args=(job.id,),
                                          name=f'job-{job.id}', daemon=True)
                with self._lock:
                    self.current_jobs[job.id] = {'thread': thread, 'meeting_id': job.meeting_id}
                thread.start()

    # ------------------------------------------------------------------ job execution
    def _run_job(self, job_id: int):
        with self.app.app_context():
            job = db.session.get(WorkerJob, job_id)
            meeting = db.session.get(Meeting, job.meeting_id) if job else None
            try:
                if not meeting:
                    raise JobError(f"Meeting for job {job_id} not found", retryable=False)
                logger.info(f"Job {job_id}: processing '{meeting.title}'")

                recording_path = job.recording_path
                if not (recording_path and os.path.exists(recording_path)):
                    recording_path = self._join_and_record(job, meeting)

                transcription = self._transcribe(job, meeting, recording_path)
                self._summarize(job, meeting, transcription)

                job.status = 'completed'
                job.completed_at = utcnow()
                meeting.status = 'completed'
                meeting.is_processed = True
                db.session.commit()
                logger.info(f"Job {job_id}: completed '{meeting.title}'")

            except Exception as e:
                db.session.rollback()
                self._handle_failure(job_id, e)
            finally:
                with self._lock:
                    self.current_jobs.pop(job_id, None)
                self.wake()

    def _set_status(self, job: WorkerJob, status: str, meeting: Optional[Meeting] = None,
                    meeting_status: Optional[str] = None):
        job.status = status
        if meeting is not None and meeting_status:
            meeting.status = meeting_status
        db.session.commit()

    def _handle_failure(self, job_id: int, error: Exception):
        retryable = getattr(error, 'retryable', True)
        logger.error(f"Job {job_id} failed: {error}")
        job = db.session.get(WorkerJob, job_id)
        if not job:
            return
        meeting = db.session.get(Meeting, job.meeting_id)
        job.error_message = str(error)

        # Retrying only makes sense while there's still something to do:
        # either the meeting is still running, or we already have the audio.
        have_audio = bool(job.recording_path and os.path.exists(job.recording_path))
        meeting_still_on = bool(meeting and meeting.end_time and meeting.end_time > utcnow())
        if retryable and job.retry_count < job.max_retries and (have_audio or meeting_still_on):
            job.retry_count += 1
            job.status = 'pending'
            job.scheduled_time = utcnow() + timedelta(minutes=1 if meeting_still_on else 2)
            logger.info(f"Retrying job {job_id} (attempt {job.retry_count}/{job.max_retries})")
        else:
            job.status = 'failed'
            job.completed_at = utcnow()
            if meeting and meeting.status == 'in_progress':
                meeting.status = 'scheduled' if meeting_still_on else 'completed'
        db.session.commit()

    def _join_and_record(self, job: WorkerJob, meeting: Meeting) -> str:
        if not meeting.meeting_url:
            raise JobError("Meeting has no join URL", retryable=False)
        if meeting.end_time and meeting.end_time + timedelta(seconds=RECORDING_TAIL_SECONDS) < utcnow():
            raise JobError("Meeting has already ended", retryable=False)

        platform = self.platform_factory.create_platform(meeting.platform, meeting.meeting_url)
        # Don't join a meeting we can't record
        recorder = getattr(platform, 'recorder', None)
        if recorder is not None:
            recorder.check()
        self._set_status(job, 'joining')
        with self._lock:
            if job.id in self.current_jobs:
                self.current_jobs[job.id]['platform'] = platform

        try:
            join_result = platform.request_join()
            if not join_result.get('success'):
                raise JobError(f"Could not join: {join_result.get('error', 'unknown error')}")
            logger.info(f"Joined '{meeting.title}'")

            output_path = os.path.join(self.recordings_dir, f"meeting-{job.id}-{int(time.time())}.wav")
            platform.start_recording(output_path)   # raises with a clear message if capture isn't set up
            job.recording_path = output_path
            self._set_status(job, 'recording', meeting, 'in_progress')

            deadline = min(
                time.time() + MAX_RECORDING_SECONDS,
                time.time() + max(60, (meeting.end_time - utcnow()).total_seconds() + RECORDING_TAIL_SECONDS),
            )
            while time.time() < deadline and self.is_running:
                if self._stop_event.wait(15):
                    break
                if platform.is_meeting_ended():
                    logger.info(f"Meeting ended: '{meeting.title}'")
                    break

            recording_path = platform.stop_recording()
        finally:
            platform.leave_meeting()

        if not recording_path or not os.path.exists(recording_path) or os.path.getsize(recording_path) < 1024:
            raise JobError("Recording is empty - check the audio capture setup", retryable=False)
        return recording_path

    def _transcribe(self, job: WorkerJob, meeting: Meeting, recording_path: str) -> Transcription:
        self._set_status(job, 'transcribing')
        if not self.transcription_provider.is_configured():
            raise JobError("No transcription service configured (set ASSEMBLYAI_API_KEY or OPENAI_API_KEY)",
                           retryable=False)
        result = self.transcription_provider.transcribe_audio(recording_path)
        if not result or not result.get('transcript'):
            raise JobError("Transcription failed (see server log for the provider error)")

        # Replace any earlier transcript for this meeting (e.g. re-processing an upload)
        for old in list(meeting.transcriptions):
            MeetingSummary.query.filter_by(transcription_id=old.id).delete()
            db.session.delete(old)

        transcription = Transcription(
            meeting_id=meeting.id,
            worker_job_id=job.id,
            transcript=result['transcript'],
            confidence_score=result.get('confidence_score'),
            language=result.get('language', 'en'),
            speaker_labels=result.get('utterances') or {},
        )
        db.session.add(transcription)
        db.session.commit()
        return transcription

    def _summarize(self, job: WorkerJob, meeting: Meeting, transcription: Transcription):
        if not self.ai_summary_provider.is_configured():
            logger.info("Skipping summary: OPENAI_API_KEY not set")
            return
        self._set_status(job, 'summarizing')
        utterances = transcription.speaker_labels
        text = transcription.transcript
        if isinstance(utterances, list) and any(u.get('speaker') for u in utterances):
            text = format_utterances(utterances)   # speaker labels help attribute action items
        try:
            result = self.ai_summary_provider.generate_summary(
                transcript=text,
                meeting_title=meeting.title,
                participants=meeting.attendees,
            )
        except Exception as e:
            logger.error(f"Summary generation failed (transcript kept): {e}")
            return
        if not result:
            return
        db.session.add(MeetingSummary(
            meeting_id=meeting.id,
            transcription_id=transcription.id,
            summary=result.get('summary') or '',
            key_points=result.get('key_points') or [],
            action_items=result.get('action_items') or [],
            participants=result.get('participants') or [],
            sentiment=result.get('sentiment') or 'neutral',
        ))
        db.session.commit()

    # ------------------------------------------------------------------ API helpers (request context)
    def schedule_for_meeting(self, meeting_id: str) -> Dict:
        """Manually (re)schedule a bot for a meeting."""
        meeting = db.session.get(Meeting, meeting_id)
        if not meeting:
            return {'success': False, 'error': 'Meeting not found'}
        if not meeting.meeting_url:
            return {'success': False, 'error': 'This meeting has no Zoom/Teams/Meet link'}
        job = latest_job(meeting_id)
        if job and job.status in ACTIVE_JOB_STATUSES:
            return {'success': True, 'message': f'Already {job.status}'}
        if meeting.end_time <= utcnow():
            return {'success': False, 'error': 'Meeting is already over'}
        join_at = max(utcnow(), meeting.start_time - timedelta(minutes=2))
        meeting.status = 'scheduled'
        create_worker_job(meeting, join_at)
        db.session.commit()
        self.wake()
        return {'success': True, 'join_at': iso_utc(join_at)}

    def cancel_for_meeting(self, meeting_id: str) -> Dict:
        job = latest_job(meeting_id)
        if not job or job.status != 'pending':
            return {'success': False, 'error': 'Nothing pending to cancel'}
        job.status = 'cancelled'
        job.error_message = None
        job.completed_at = utcnow()
        db.session.commit()
        return {'success': True}

    def enqueue_upload(self, title: str, file_storage, meeting_id: Optional[str] = None) -> Dict:
        """Save an uploaded audio/video file and queue it for transcription."""
        ext = os.path.splitext(file_storage.filename or '')[1].lower() or '.bin'
        if meeting_id:
            meeting = db.session.get(Meeting, meeting_id)
            if not meeting:
                raise ValueError('Meeting not found')
        else:
            now = utcnow()
            meeting = Meeting(id=f"upload-{uuid.uuid4().hex}", title=title or 'Uploaded recording',
                              start_time=now, end_time=now, platform='upload', status='scheduled')
            db.session.add(meeting)
            db.session.flush()

        path = os.path.join(self.recordings_dir, f"upload-{uuid.uuid4().hex}{ext}")
        file_storage.save(path)
        job = create_worker_job(meeting, utcnow())
        job.recording_path = path
        db.session.commit()
        self.wake()
        return {'meeting_id': meeting.id, 'job_id': job.id}

    def get_status(self) -> Dict:
        with self._lock:
            running = dict(self.current_jobs)
        active = []
        for job_id in running:
            job = db.session.get(WorkerJob, job_id)
            if not job:
                continue
            meeting = db.session.get(Meeting, job.meeting_id)
            active.append({
                'job_id': job_id,
                'meeting_id': job.meeting_id,
                'meeting_title': meeting.title if meeting else 'Unknown',
                'status': job.status,
                'started_at': iso_utc(job.started_at),
            })
        return {
            'worker_id': self.worker_id,
            'is_running': self.is_running,
            'active_jobs': active,
            'queue_length': WorkerJob.query.filter_by(status='pending').count(),
        }

    def recent_jobs(self, limit: int = 15) -> List[Dict]:
        jobs = WorkerJob.query.order_by(WorkerJob.updated_at.desc()).limit(limit).all()
        out = []
        for job in jobs:
            meeting = db.session.get(Meeting, job.meeting_id)
            out.append({
                'job_id': job.id,
                'meeting_id': job.meeting_id,
                'meeting_title': meeting.title if meeting else 'Unknown',
                'status': job.status,
                'error': job.error_message,
                'retry_count': job.retry_count,
                'updated_at': iso_utc(job.updated_at),
            })
        return out

    def list_transcripts(self) -> List[Dict]:
        rows = Transcription.query.order_by(Transcription.created_at.desc()).limit(100).all()
        out = []
        for t in rows:
            meeting = db.session.get(Meeting, t.meeting_id)
            summary = MeetingSummary.query.filter_by(transcription_id=t.id).first()
            out.append({
                'meeting_id': t.meeting_id,
                'title': meeting.title if meeting else 'Unknown',
                'platform': meeting.platform if meeting else None,
                'meeting_time': iso_utc(meeting.start_time) if meeting else None,
                'created_at': iso_utc(t.created_at),
                'preview': (summary.summary if summary and summary.summary else t.transcript)[:240],
                'has_summary': summary is not None,
            })
        return out

    def get_transcript(self, meeting_id: str) -> Optional[Dict]:
        transcription = Transcription.query.filter_by(meeting_id=meeting_id) \
            .order_by(Transcription.created_at.desc()).first()
        if not transcription:
            return None
        meeting = db.session.get(Meeting, meeting_id)
        summary = MeetingSummary.query.filter_by(transcription_id=transcription.id).first()
        labels = transcription.speaker_labels
        result = {
            'meeting_id': meeting_id,
            'title': meeting.title if meeting else 'Unknown',
            'meeting_time': iso_utc(meeting.start_time) if meeting else None,
            'transcript': transcription.transcript,
            'utterances': labels if isinstance(labels, list) else [],
            'confidence_score': transcription.confidence_score,
            'language': transcription.language,
            'created_at': iso_utc(transcription.created_at),
            'summary': None,
        }
        if summary:
            result['summary'] = {
                'summary': summary.summary,
                'key_points': summary.key_points,
                'action_items': summary.action_items,
                'participants': summary.participants,
                'sentiment': summary.sentiment,
            }
        return result

    def delete_meeting_data(self, meeting_id: str) -> bool:
        meeting = db.session.get(Meeting, meeting_id)
        if not meeting:
            return False
        for job in meeting.worker_jobs:
            if job.status in ACTIVE_JOB_STATUSES and job.status != 'pending':
                raise ValueError('A job for this meeting is still running')
            if job.recording_path and os.path.exists(job.recording_path):
                os.remove(job.recording_path)
        MeetingSummary.query.filter_by(meeting_id=meeting_id).delete()
        if meeting.platform == 'upload':
            db.session.delete(meeting)
        else:
            for t in list(meeting.transcriptions):
                db.session.delete(t)
            for j in list(meeting.worker_jobs):
                db.session.delete(j)
            meeting.is_processed = False
        db.session.commit()
        return True
