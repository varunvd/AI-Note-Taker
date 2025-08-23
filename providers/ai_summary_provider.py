"""
AI Summary Provider for generating meeting summaries
"""
import os
import re
from typing import Dict, List, Optional

class AISummaryProvider:
    """Generates AI-powered meeting summaries"""

    def __init__(self):
        self.openai_key = os.getenv('OPENAI_API_KEY')

    def generate_summary(self, transcript: str, meeting_title: str = "", participants: List[str] = None) -> Optional[Dict]:
        """Generate AI summary from meeting transcript"""

        if self.openai_key:
            result = self._generate_with_openai(transcript, meeting_title, participants)
            if result:
                return result

        # No AI summary service available
        print("No AI summary service available. Please set OPENAI_API_KEY")
        return None

    def _generate_with_openai(self, transcript: str, meeting_title: str, participants: List[str]) -> Optional[Dict]:
        """Generate summary using OpenAI GPT"""
        try:
            import openai

            openai.api_key = self.openai_key

            prompt = f"""Please analyze the following meeting transcript and generate a structured summary:

Meeting Title: {meeting_title}
Participants: {', '.join(participants or [])}

Transcript:
{transcript}

Please provide:
1. A concise summary (2-3 sentences)
2. Key discussion points (bullet points)
3. Action items with assigned persons
4. Overall sentiment (positive/neutral/negative)

Format your response as JSON with keys: summary, key_points, action_items, participants, sentiment"""

            response = openai.ChatCompletion.create(
                model="gpt-3.5-turbo",
                messages=[
                    {"role": "system", "content": "You are a helpful assistant that summarizes meeting transcripts."},
                    {"role": "user", "content": prompt}
                ],
                max_tokens=1000,
                temperature=0.3
            )

            content = response.choices[0].message.content

            # Try to parse JSON response
            import json
            try:
                result = json.loads(content)
                return result
            except json.JSONDecodeError:
                # Fallback parsing if not valid JSON
                return self._parse_openai_response(content)

        except Exception as e:
            print(f"Error generating OpenAI summary: {e}")
            return None

    def _parse_openai_response(self, content: str) -> Dict:
        """Parse OpenAI response if not in JSON format"""
        lines = content.split('\n')

        summary = ""
        key_points = []
        action_items = []
        sentiment = "neutral"

        current_section = None

        for line in lines:
            line = line.strip()
            if not line:
                continue

            if any(word in line.lower() for word in ['summary', 'overview']):
                current_section = 'summary'
            elif any(word in line.lower() for word in ['key points', 'discussion', 'main']):
                current_section = 'key_points'
            elif any(word in line.lower() for word in ['action', 'todo', 'task']):
                current_section = 'action_items'
            elif 'sentiment' in line.lower():
                current_section = 'sentiment'
                sentiment_match = re.search(r'(positive|negative|neutral)', line.lower())
                if sentiment_match:
                    sentiment = sentiment_match.group(1)
            elif line.startswith('-') or line.startswith('•') or line.startswith('*'):
                if current_section == 'key_points':
                    key_points.append(line[1:].strip())
                elif current_section == 'action_items':
                    action_items.append(line[1:].strip())
            elif current_section == 'summary':
                if summary:
                    summary += " " + line
                else:
                    summary = line

        return {
            'summary': summary,
            'key_points': key_points,
            'action_items': action_items,
            'participants': self._extract_participants_from_transcript(content),
            'sentiment': sentiment
        }



    def _extract_participants_from_transcript(self, transcript: str) -> List[str]:
        """Extract participant names from transcript"""
        # Look for speaker patterns like "**Name:**" or "Name:"
        patterns = [
            r'\*\*([A-Za-z]+):\*\*',  # **Name:**
            r'^([A-Za-z]+):\s',  # Name: at start of line
        ]

        participants = set()

        for pattern in patterns:
            matches = re.findall(pattern, transcript, re.MULTILINE)
            participants.update(matches)

        return list(participants)
