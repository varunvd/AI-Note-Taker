"""
System-audio recorder backed by ffmpeg.

The bot's browser plays the meeting audio to an output device; we record
that device. Configure it with RECORDING_AUDIO_INPUT as "<format>:<device>":

  Docker / Linux (PulseAudio, set up by docker/entrypoint.sh):
      pulse:meetbot.monitor
  macOS (install BlackHole and route Chrome's output to it):
      avfoundation::BlackHole 2ch
  Windows:
      dshow:audio=CABLE Output (VB-Audio Virtual Cable)
"""
import os
import shutil
import subprocess
import time
from typing import Optional

from utils.logger import setup_logger

logger = setup_logger()


class RecordingNotConfigured(RuntimeError):
    retryable = False   # retrying won't help until the server is reconfigured


class AudioRecorder:
    def __init__(self, audio_input: Optional[str] = None):
        self.audio_input = audio_input if audio_input is not None else os.getenv('RECORDING_AUDIO_INPUT', '')
        self.process: Optional[subprocess.Popen] = None
        self.output_path: Optional[str] = None

    @staticmethod
    def status() -> dict:
        audio_input = os.getenv('RECORDING_AUDIO_INPUT', '')
        return {
            'ffmpeg': bool(shutil.which('ffmpeg')),
            'audio_input': audio_input or None,
            'ready': bool(shutil.which('ffmpeg') and audio_input),
        }

    def check(self):
        """Raise RecordingNotConfigured if recording can't possibly work."""
        if not shutil.which('ffmpeg'):
            raise RecordingNotConfigured('ffmpeg is not installed, so meeting audio cannot be recorded')
        if not self.audio_input or ':' not in self.audio_input:
            raise RecordingNotConfigured(
                'RECORDING_AUDIO_INPUT is not set (e.g. "pulse:meetbot.monitor" in Docker, '
                '"avfoundation::BlackHole 2ch" on macOS); see README "Audio capture"')

    def start(self, output_path: str):
        self.check()
        fmt, device = self.audio_input.split(':', 1)
        os.makedirs(os.path.dirname(output_path) or '.', exist_ok=True)
        cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
               '-f', fmt, '-i', device,
               '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', output_path]
        logger.info(f"Recording audio: {' '.join(cmd)}")
        self.process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        self.output_path = output_path
        time.sleep(1.5)
        if self.process.poll() is not None:
            err = self.process.stderr.read().decode(errors='replace').strip()
            self.process = None
            raise RuntimeError(f"ffmpeg could not open audio input '{self.audio_input}': {err}")

    def stop(self) -> Optional[str]:
        if not self.process:
            return self.output_path
        try:
            self.process.communicate(input=b'q', timeout=15)   # 'q' lets ffmpeg finalize the WAV header
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        except Exception as e:
            logger.error(f"Error stopping ffmpeg: {e}")
        finally:
            self.process = None
        return self.output_path
