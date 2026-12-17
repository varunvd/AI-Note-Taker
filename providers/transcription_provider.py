"""
Transcription Provider - converts recorded audio to text.

AssemblyAI is preferred (speaker diarization); OpenAI is the fallback.
"""
import os
import shutil
import subprocess
import tempfile
import time
from typing import Dict, List, Optional

import requests

from utils.logger import setup_logger

logger = setup_logger()

ASSEMBLYAI_BASE = 'https://api.assemblyai.com/v2'
OPENAI_MAX_BYTES = 25 * 1024 * 1024
TRANSCRIBE_TIMEOUT_SECONDS = int(os.getenv('TRANSCRIBE_TIMEOUT_SECONDS', '3600'))


class TranscriptionProvider:
    def __init__(self):
        self.assemblyai_key = os.getenv('ASSEMBLYAI_API_KEY')
        self.openai_key = os.getenv('OPENAI_API_KEY')
        self.openai_model = os.getenv('OPENAI_TRANSCRIBE_MODEL', 'whisper-1')

    def is_configured(self) -> bool:
        return bool(self.assemblyai_key or self.openai_key)

    def transcribe_audio(self, audio_file_path: str) -> Optional[Dict]:
        """
        Returns {'transcript', 'confidence_score', 'language', 'utterances'}
        where utterances is a list of {speaker, start, end, text} (seconds).
        """
        if not os.path.exists(audio_file_path):
            logger.error(f"Audio file not found: {audio_file_path}")
            return None

        if self.assemblyai_key:
            try:
                return self._transcribe_with_assemblyai(audio_file_path)
            except Exception as e:
                logger.error(f"AssemblyAI transcription failed: {e}")

        if self.openai_key:
            try:
                return self._transcribe_with_openai(audio_file_path)
            except Exception as e:
                logger.error(f"OpenAI transcription failed: {e}")

        return None

    # ------------------------------------------------------------------ AssemblyAI
    def _transcribe_with_assemblyai(self, path: str) -> Dict:
        headers = {'authorization': self.assemblyai_key}

        # The upload endpoint expects the raw bytes as the request body
        # (the old code sent multipart/form-data, which AssemblyAI can't decode).
        with open(path, 'rb') as f:
            upload = requests.post(f'{ASSEMBLYAI_BASE}/upload', headers=headers, data=f, timeout=600)
        upload.raise_for_status()

        request = requests.post(f'{ASSEMBLYAI_BASE}/transcript', headers=headers, timeout=60, json={
            'audio_url': upload.json()['upload_url'],
            'speaker_labels': True,
            'language_detection': True,
        })
        request.raise_for_status()
        transcript_id = request.json()['id']

        deadline = time.time() + TRANSCRIBE_TIMEOUT_SECONDS
        while time.time() < deadline:
            poll = requests.get(f'{ASSEMBLYAI_BASE}/transcript/{transcript_id}', headers=headers, timeout=60)
            poll.raise_for_status()
            result = poll.json()
            if result['status'] == 'completed':
                utterances = [{
                    'speaker': f"Speaker {u.get('speaker', '?')}",
                    'start': (u.get('start') or 0) / 1000,
                    'end': (u.get('end') or 0) / 1000,
                    'text': u.get('text', ''),
                } for u in (result.get('utterances') or [])]
                return {
                    'transcript': result.get('text') or '',
                    'confidence_score': result.get('confidence'),
                    'language': result.get('language_code') or 'en',
                    'utterances': utterances,
                }
            if result['status'] == 'error':
                raise RuntimeError(result.get('error') or 'unknown AssemblyAI error')
            time.sleep(5)
        raise TimeoutError('AssemblyAI transcription timed out')

    # ------------------------------------------------------------------ OpenAI
    def _transcribe_with_openai(self, path: str) -> Dict:
        from openai import OpenAI

        client = OpenAI(api_key=self.openai_key)
        upload_path, tmp = self._shrink_for_openai(path)
        try:
            with open(upload_path, 'rb') as f:
                if self.openai_model == 'whisper-1':
                    resp = client.audio.transcriptions.create(model='whisper-1', file=f,
                                                              response_format='verbose_json')
                    segments = getattr(resp, 'segments', None) or []
                    utterances = [{'speaker': '', 'start': s.start, 'end': s.end, 'text': s.text.strip()}
                                  for s in segments]
                    return {'transcript': resp.text, 'confidence_score': None,
                            'language': getattr(resp, 'language', None) or 'en', 'utterances': utterances}
                # gpt-4o-transcribe & friends only support json/text output
                resp = client.audio.transcriptions.create(model=self.openai_model, file=f)
                return {'transcript': resp.text, 'confidence_score': None, 'language': 'en', 'utterances': []}
        finally:
            if tmp:
                os.remove(tmp)

    @staticmethod
    def _shrink_for_openai(path: str):
        """OpenAI rejects files over 25 MB; re-encode to low-bitrate mono if ffmpeg is available."""
        if os.path.getsize(path) <= OPENAI_MAX_BYTES:
            return path, None
        if not shutil.which('ffmpeg'):
            raise RuntimeError('Recording is over 25 MB; install ffmpeg so it can be compressed for OpenAI')
        fd, out = tempfile.mkstemp(suffix='.mp3')
        os.close(fd)
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', path, '-ac', '1', '-ar', '16000',
                        '-b:a', '24k', out], check=True)
        if os.path.getsize(out) > OPENAI_MAX_BYTES:
            os.remove(out)
            raise RuntimeError('Recording too long for OpenAI transcription (>~2h); use AssemblyAI')
        return out, out


def format_utterances(utterances: List[Dict]) -> str:
    """Speaker-labelled transcript text, used as LLM input when available."""
    lines = []
    for u in utterances:
        prefix = f"{u['speaker']}: " if u.get('speaker') else ''
        lines.append(f"{prefix}{u.get('text', '')}")
    return '\n'.join(lines)
