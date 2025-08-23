"""
Transcription Provider for converting audio to text
"""
import os
import tempfile
from typing import Dict, Optional

class TranscriptionProvider:
    """Handles audio transcription using various services"""

    def __init__(self):
        self.assemblyai_key = os.getenv('ASSEMBLYAI_API_KEY')
        self.openai_key = os.getenv('OPENAI_API_KEY')

    def transcribe_audio(self, audio_file_path: str) -> Optional[Dict]:
        """Transcribe audio file to text"""

        # Check if file exists
        if not os.path.exists(audio_file_path):
            print(f"Audio file not found: {audio_file_path}")
            return None

        # Try AssemblyAI first (if API key available)
        if self.assemblyai_key:
            result = self._transcribe_with_assemblyai(audio_file_path)
            if result:
                return result

        # Try OpenAI Whisper API (if API key available)  
        if self.openai_key:
            result = self._transcribe_with_openai(audio_file_path)
            if result:
                return result

        # No transcription service available
        print("No transcription service available. Please set ASSEMBLYAI_API_KEY or OPENAI_API_KEY")
        return None

    def _transcribe_with_assemblyai(self, audio_file_path: str) -> Optional[Dict]:
        """Transcribe using AssemblyAI"""
        try:
            import requests
            import json

            # Upload file
            headers = {'authorization': self.assemblyai_key}

            with open(audio_file_path, 'rb') as audio_file:
                upload_response = requests.post(
                    'https://api.assemblyai.com/v2/upload',
                    headers=headers,
                    files={'audio': audio_file}
                )

            if upload_response.status_code != 200:
                return None

            audio_url = upload_response.json()['upload_url']

            # Request transcription
            transcript_request = {
                'audio_url': audio_url,
                'speaker_labels': True,  # Enable speaker diarization
                'auto_chapters': True,
                'sentiment_analysis': True
            }

            transcript_response = requests.post(
                'https://api.assemblyai.com/v2/transcript',
                json=transcript_request,
                headers=headers
            )

            if transcript_response.status_code != 200:
                return None

            transcript_id = transcript_response.json()['id']

            # Poll for completion
            while True:
                polling_response = requests.get(
                    f'https://api.assemblyai.com/v2/transcript/{transcript_id}',
                    headers=headers
                )

                if polling_response.status_code != 200:
                    break

                result = polling_response.json()

                if result['status'] == 'completed':
                    return {
                        'transcript': result['text'],
                        'confidence_score': result.get('confidence', 0.0),
                        'language': 'en',
                        'speaker_labels': self._format_speaker_labels(result.get('utterances', []))
                    }
                elif result['status'] == 'error':
                    print(f"AssemblyAI transcription error: {result.get('error')}")
                    break

                import time
                time.sleep(3)

        except Exception as e:
            print(f"Error with AssemblyAI transcription: {e}")

        return None

    def _transcribe_with_openai(self, audio_file_path: str) -> Optional[Dict]:
        """Transcribe using OpenAI Whisper API"""
        try:
            import openai

            openai.api_key = self.openai_key

            with open(audio_file_path, 'rb') as audio_file:
                transcript = openai.Audio.transcribe(
                    model="whisper-1",
                    file=audio_file,
                    response_format="verbose_json"
                )

            return {
                'transcript': transcript['text'],
                'confidence_score': 0.95,  # Whisper doesn't provide confidence scores
                'language': transcript.get('language', 'en'),
                'speaker_labels': {}  # Whisper API doesn't support speaker diarization
            }

        except Exception as e:
            print(f"Error with OpenAI transcription: {e}")
            return None



    def _format_speaker_labels(self, utterances: list) -> Dict:
        """Format AssemblyAI utterances into speaker labels"""
        speaker_labels = {}

        for utterance in utterances:
            speaker = f"Speaker {utterance.get('speaker', 'Unknown')}"
            start_time = utterance.get('start', 0) / 1000  # Convert to seconds
            end_time = utterance.get('end', 0) / 1000

            time_label = f"{int(start_time//60)}:{int(start_time%60):02d}-{int(end_time//60)}:{int(end_time%60):02d}"

            if speaker not in speaker_labels:
                speaker_labels[speaker] = []

            speaker_labels[speaker].append(time_label)

        return speaker_labels
