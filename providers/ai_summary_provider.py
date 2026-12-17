"""
AI Summary Provider - turns a transcript into a structured summary.
"""
import json
import os
from typing import Dict, List, Optional

from utils.logger import setup_logger

logger = setup_logger()

# Roughly 100k tokens of transcript; longer transcripts are trimmed from the middle.
MAX_TRANSCRIPT_CHARS = int(os.getenv('SUMMARY_MAX_CHARS', '400000'))

SYSTEM_PROMPT = (
    "You summarize meeting transcripts for the people who attended. Be concrete and faithful to the "
    "transcript; never invent decisions, owners or dates that weren't said. Reply with a JSON object only."
)

USER_TEMPLATE = """Meeting title: {title}
Invited participants: {participants}

Transcript:
\"\"\"
{transcript}
\"\"\"

Return a JSON object with exactly these keys:
- "summary": 2-4 sentence overview of what the meeting covered and concluded.
- "key_points": array of short strings, the main topics, decisions and conclusions.
- "action_items": array of objects {{"task": string, "owner": string or null, "due": string or null}}.
- "participants": array of names of people who actually spoke or were referred to as present.
- "sentiment": one of "positive", "neutral", "negative".
If the transcript is empty or not a meeting, say so in "summary" and leave the arrays empty."""


class AISummaryProvider:
    def __init__(self):
        self.openai_key = os.getenv('OPENAI_API_KEY')
        self.model = os.getenv('OPENAI_SUMMARY_MODEL', 'gpt-4o-mini')

    def is_configured(self) -> bool:
        return bool(self.openai_key)

    def generate_summary(self, transcript: str, meeting_title: str = "",
                         participants: Optional[List[str]] = None) -> Optional[Dict]:
        if not self.openai_key or not transcript.strip():
            return None
        from openai import OpenAI

        if len(transcript) > MAX_TRANSCRIPT_CHARS:
            half = MAX_TRANSCRIPT_CHARS // 2
            transcript = transcript[:half] + "\n[... middle of transcript omitted for length ...]\n" + transcript[-half:]

        client = OpenAI(api_key=self.openai_key)
        response = client.chat.completions.create(
            model=self.model,
            temperature=0.2,
            response_format={'type': 'json_object'},
            messages=[
                {'role': 'system', 'content': SYSTEM_PROMPT},
                {'role': 'user', 'content': USER_TEMPLATE.format(
                    title=meeting_title or 'Untitled',
                    participants=', '.join(p for p in (participants or []) if p) or 'unknown',
                    transcript=transcript,
                )},
            ],
        )
        return normalize_summary(json.loads(response.choices[0].message.content))


def normalize_summary(data: Dict) -> Dict:
    """Coerce model output into the shape the UI expects."""
    def str_list(value):
        if not isinstance(value, list):
            return []
        return [str(v).strip() for v in value if str(v).strip()]

    actions = []
    for item in data.get('action_items') or []:
        if isinstance(item, dict):
            task = str(item.get('task') or item.get('description') or '').strip()
            if task:
                actions.append({'task': task, 'owner': item.get('owner') or None, 'due': item.get('due') or None})
        elif str(item).strip():
            actions.append({'task': str(item).strip(), 'owner': None, 'due': None})

    sentiment = str(data.get('sentiment') or 'neutral').lower()
    if sentiment not in ('positive', 'neutral', 'negative'):
        sentiment = 'neutral'

    return {
        'summary': str(data.get('summary') or '').strip(),
        'key_points': str_list(data.get('key_points')),
        'action_items': actions,
        'participants': str_list(data.get('participants')),
        'sentiment': sentiment,
    }
