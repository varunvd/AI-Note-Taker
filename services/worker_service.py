"""
Worker Service - Handles meeting joining, recording, and transcription
"""
import time
import threading
import uuid
from datetime import datetime, timedelta
from typing import List, Dict, Optional
import os

from database.models import db, Meeting, WorkerJob, Transcription, MeetingSummary
from platforms.meeting_platform import MeetingPlatformFactory
from providers.transcription_provider import TranscriptionProvider
from providers.ai_summary_provider import AISummaryProvider
from utils.logger import setup_logger

logger = setup_logger()

class WorkerService:
    def __init__(self):
        self.is_running = False
        self.worker_id = f"worker-{uuid.uuid4().hex[:8]}"
        self.platform_factory = MeetingPlatformFactory()
        self.transcription_provider = TranscriptionProvider()
        self.ai_summary_provider = AISummaryProvider()
        self.current_jobs = {}
        self._stop_event = threading.Event()

    def start(self):
        """Start the worker service"""
        logger.info(f"Starting Worker Service: {self.worker_id}")
        self.is_running = True

        # Start job processing loop
        threading.Thread(target=self._job_processing_loop, daemon=True).start()

        logger.info(f"Worker Service {self.worker_id} started successfully")

        # Keep the service running
        try:
            while self.is_running and not self._stop_event.is_set():
                time.sleep(1)
        except KeyboardInterrupt:
            self.stop()

    def stop(self):
        """Stop the worker service"""
        logger.info(f"Stopping Worker Service: {self.worker_id}")
        self.is_running = False

        # Clean up active jobs
        for job_id, job_info in self.current_jobs.items():
            try:
                if 'platform' in job_info:
                    job_info['platform'].leave_meeting()
            except Exception as e:
                logger.error(f"Error cleaning up job {job_id}: {e}")

        self._stop_event.set()
        logger.info(f"Worker Service {self.worker_id} stopped")

    def _job_processing_loop(self):
        """Main job processing loop"""
        while self.is_running:
            try:
                self._check_for_pending_jobs()
                self._monitor_active_jobs()
                time.sleep(10)  # Check every 10 seconds
            except Exception as e:
                logger.error(f"Error in job processing loop: {e}")
                time.sleep(30)  # Wait longer on error

    def _check_for_pending_jobs(self):
        """Check for pending jobs that need to be processed"""
        try:
            from app import app
            
            with app.app_context():
                current_time = datetime.utcnow()

                # Find jobs scheduled to start now
                pending_jobs = WorkerJob.query.filter(
                    WorkerJob.status == 'pending',
                    WorkerJob.scheduled_time <= current_time
                ).all()

                for job in pending_jobs:
                    # Skip if job is already being processed
                    if job.id in self.current_jobs:
                        continue
                    
                    # Double-check job status to prevent race conditions
                    job = WorkerJob.query.get(job.id)
                    if not job or job.status != 'pending':
                        continue
                    
                    if len(self.current_jobs) < 3:  # Limit concurrent jobs
                        self._start_job(job)

        except Exception as e:
            logger.error(f"Error checking for pending jobs: {e}")

    def _start_job(self, job: WorkerJob):
        """Start processing a worker job"""
        try:
            from app import app
            
            with app.app_context():
                # Check if job is already being processed
                if job.id in self.current_jobs:
                    logger.info(f"Job {job.id} is already being processed, skipping")
                    return
                
                # Double-check job status in database
                job = WorkerJob.query.get(job.id)
                if not job or job.status != 'pending':
                    logger.info(f"Job {job.id if job else 'unknown'} is not pending, skipping")
                    return
                
                job.worker_id = self.worker_id
                job.status = 'assigned'
                job.started_at = datetime.utcnow()
                db.session.commit()

                logger.info(f"Starting job {job.id} for meeting {job.meeting_id}")

                # Start job in separate thread
                thread = threading.Thread(
                    target=self._process_job,
                    args=(job,),
                    daemon=True
                )
                thread.start()

                self.current_jobs[job.id] = {
                    'job': job,
                    'thread': thread,
                    'status': 'starting'
                }

        except Exception as e:
            logger.error(f"Failed to start job {job.id}: {e}")
            with app.app_context():
                job.status = 'failed'
                job.error_message = str(e)
                job.completed_at = datetime.utcnow()
                db.session.commit()

    def _process_job(self, job: WorkerJob):
        """Process a single worker job"""
        try:
            from app import app
            
            with app.app_context():
                meeting = Meeting.query.get(job.meeting_id)
                if not meeting:
                    raise Exception(f"Meeting {job.meeting_id} not found")

                logger.info(f"Processing meeting: {meeting.title}")

                # Join the meeting
                platform = self._join_meeting(job, meeting)
                if not platform:
                    return

                # Record the meeting
                recording_path = self._record_meeting(job, meeting, platform)
                if not recording_path:
                    return

                # Transcribe the recording
                transcript = self._transcribe_recording(job, meeting, recording_path)
                if not transcript:
                    return

                # Generate AI summary
                self._generate_summary(job, meeting, transcript)

                # Mark job as completed
                job.status = 'completed'
                job.completed_at = datetime.utcnow()
                meeting.status = 'completed'
                meeting.is_processed = True
                db.session.commit()

                logger.info(f"Successfully completed job {job.id} for meeting {meeting.title}")

        except Exception as e:
            logger.error(f"Error processing job {job.id}: {e}")
            with app.app_context():
                job.status = 'failed'
                job.error_message = str(e)
                job.completed_at = datetime.utcnow()

                if job.retry_count < job.max_retries:
                    job.retry_count += 1
                    job.status = 'pending'
                    job.scheduled_time = datetime.utcnow() + timedelta(minutes=5)
                    logger.info(f"Retrying job {job.id} (attempt {job.retry_count}/{job.max_retries})")

                db.session.commit()
        finally:
            # Clean up
            if job.id in self.current_jobs:
                del self.current_jobs[job.id]

    def _join_meeting(self, job: WorkerJob, meeting: Meeting) -> Optional[object]:
        """Join a meeting and return the platform instance"""
        try:
            if not meeting.meeting_url:
                raise Exception("No meeting URL provided")

            job.status = 'joining'
            db.session.commit()

            platform = self.platform_factory.create_platform(meeting.platform, meeting.meeting_url)

            # Request to join meeting
            join_result = platform.request_join()

            if not join_result['success']:
                error_msg = join_result.get('error', 'Failed to join meeting')
                logger.warning(f"Failed to join meeting {meeting.id}: {error_msg}")

                job.status = 'failed'
                job.error_message = f"Join denied: {error_msg}"
                job.completed_at = datetime.utcnow()
                db.session.commit()
                return None

            logger.info(f"Successfully joined meeting: {meeting.title}")

            # Store platform instance for cleanup
            if job.id in self.current_jobs:
                self.current_jobs[job.id]['platform'] = platform

            return platform

        except Exception as e:
            logger.error(f"Error joining meeting {meeting.id}: {e}")
            job.status = 'failed'
            job.error_message = f"Join error: {str(e)}"
            job.completed_at = datetime.utcnow()
            db.session.commit()
            return None

    def _record_meeting(self, job: WorkerJob, meeting: Meeting, platform) -> Optional[str]:
        """Record the meeting and return recording path"""
        try:
            job.status = 'recording'
            meeting.status = 'in_progress'
            db.session.commit()

            # Start recording
            recording_started = platform.start_recording()
            if not recording_started:
                raise Exception("Failed to start recording")

            logger.info(f"Started recording meeting: {meeting.title}")

            # Calculate recording duration (meeting duration + 5 min buffer)
            meeting_duration = (meeting.end_time - meeting.start_time).total_seconds()
            recording_duration = min(meeting_duration + 300, 7200)  # Max 2 hours

            # Wait for meeting to end or max duration
            start_time = time.time()
            while time.time() - start_time < recording_duration and self.is_running:
                time.sleep(30)  # Check every 30 seconds

                # Check if meeting ended early
                if platform.is_meeting_ended():
                    logger.info(f"Meeting ended early: {meeting.title}")
                    break

            # Stop recording
            recording_path = platform.stop_recording()
            logger.info(f"Stopped recording meeting: {meeting.title}, saved to: {recording_path}")

            return recording_path

        except Exception as e:
            logger.error(f"Error recording meeting {meeting.id}: {e}")
            try:
                platform.stop_recording()
                platform.leave_meeting()
            except:
                pass
            raise e

    def _transcribe_recording(self, job: WorkerJob, meeting: Meeting, recording_path: str) -> Optional[Transcription]:
        """Transcribe the meeting recording"""
        try:
            job.status = 'transcribing'
            db.session.commit()

            logger.info(f"Starting transcription for meeting: {meeting.title}")

            # Transcribe audio
            transcript_result = self.transcription_provider.transcribe_audio(recording_path)

            if not transcript_result:
                raise Exception("Transcription failed")

            # Create transcription record
            transcription = Transcription(
                meeting_id=meeting.id,
                worker_job_id=job.id,
                transcript=transcript_result['transcript'],
                confidence_score=transcript_result.get('confidence_score'),
                language=transcript_result.get('language', 'en'),
                speaker_labels=transcript_result.get('speaker_labels', {})
            )

            db.session.add(transcription)
            db.session.commit()

            logger.info(f"Transcription completed for meeting: {meeting.title}")
            return transcription

        except Exception as e:
            logger.error(f"Error transcribing meeting {meeting.id}: {e}")
            raise e

    def _generate_summary(self, job: WorkerJob, meeting: Meeting, transcription: Transcription):
        """Generate AI summary of the meeting"""
        try:
            logger.info(f"Generating summary for meeting: {meeting.title}")

            summary_result = self.ai_summary_provider.generate_summary(
                transcript=transcription.transcript,
                meeting_title=meeting.title,
                participants=meeting.attendees
            )

            if summary_result:
                summary = MeetingSummary(
                    meeting_id=meeting.id,
                    transcription_id=transcription.id,
                    summary=summary_result['summary'],
                    key_points=summary_result.get('key_points', []),
                    action_items=summary_result.get('action_items', []),
                    participants=summary_result.get('participants', []),
                    sentiment=summary_result.get('sentiment', 'neutral')
                )

                db.session.add(summary)
                db.session.commit()

                logger.info(f"Summary generated for meeting: {meeting.title}")

        except Exception as e:
            logger.error(f"Error generating summary for meeting {meeting.id}: {e}")
            # Don't fail the job for summary errors

    def _monitor_active_jobs(self):
        """Monitor active jobs and update their status"""
        for job_id, job_info in list(self.current_jobs.items()):
            try:
                job = job_info['job']
                thread = job_info['thread']

                # Check if thread is still alive
                if not thread.is_alive():
                    # Thread finished, clean up
                    del self.current_jobs[job_id]

            except Exception as e:
                logger.error(f"Error monitoring job {job_id}: {e}")

    def schedule_for_meeting(self, meeting_id: str) -> bool:
        """Manually schedule a worker for a meeting"""
        try:
            meeting = Meeting.query.get(meeting_id)
            if not meeting:
                return False

            # Check if already scheduled
            existing_job = WorkerJob.query.filter_by(meeting_id=meeting_id).first()
            if existing_job:
                return True

            # Create new job
            worker_job = WorkerJob(
                meeting_id=meeting_id,
                scheduled_time=datetime.utcnow(),
                status='pending'
            )

            db.session.add(worker_job)
            db.session.commit()

            logger.info(f"Manually scheduled worker for meeting: {meeting.title}")
            return True

        except Exception as e:
            logger.error(f"Failed to schedule worker for meeting {meeting_id}: {e}")
            db.session.rollback()
            return False

    def get_status(self) -> Dict:
        """Get current worker service status"""
        try:
            active_jobs = []
            for job_id, job_info in self.current_jobs.items():
                job = job_info['job']
                meeting = Meeting.query.get(job.meeting_id)

                active_jobs.append({
                    'job_id': job_id,
                    'meeting_title': meeting.title if meeting else 'Unknown',
                    'status': job.status,
                    'started_at': job.started_at.isoformat() if job.started_at else None
                })

            # Get queue length
            queue_length = WorkerJob.query.filter_by(status='pending').count()

            return {
                'worker_id': self.worker_id,
                'is_running': self.is_running,
                'active_jobs': active_jobs,
                'queue_length': queue_length
            }

        except Exception as e:
            logger.error(f"Error getting worker status: {e}")
            return {
                'worker_id': self.worker_id,
                'is_running': self.is_running,
                'active_jobs': [],
                'queue_length': 0,
                'error': str(e)
            }

    def get_transcript(self, meeting_id: str) -> Optional[Dict]:
        """Get transcript for a meeting"""
        try:
            transcription = Transcription.query.filter_by(meeting_id=meeting_id).first()
            if not transcription:
                return None

            summary = MeetingSummary.query.filter_by(meeting_id=meeting_id).first()

            result = {
                'meeting_id': meeting_id,
                'transcript': transcription.transcript,
                'confidence_score': transcription.confidence_score,
                'language': transcription.language,
                'speaker_labels': transcription.speaker_labels,
                'created_at': transcription.created_at.isoformat()
            }

            if summary:
                result['summary'] = {
                    'summary': summary.summary,
                    'key_points': summary.key_points,
                    'action_items': summary.action_items,
                    'participants': summary.participants,
                    'sentiment': summary.sentiment
                }

            return result

        except Exception as e:
            logger.error(f"Error getting transcript for meeting {meeting_id}: {e}")
            return None
