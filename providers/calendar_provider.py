"""
Calendar Provider Factory and Base Classes
"""
import os
from abc import ABC, abstractmethod
from typing import Dict, List, Optional
from datetime import datetime

class CalendarProvider(ABC):
    """Abstract base class for calendar providers"""

    def __init__(self, credentials: Optional[Dict] = None):
        self.credentials = credentials or {}

    @abstractmethod
    def get_auth_url(self) -> str:
        """Get OAuth authorization URL"""
        pass

    @abstractmethod
    def exchange_code_for_tokens(self, code: str) -> Optional[Dict]:
        """Exchange authorization code for access tokens"""
        pass

    @abstractmethod
    def get_events(self, start_time: datetime, end_time: datetime) -> List[Dict]:
        """Get calendar events within time range"""
        pass

    @abstractmethod
    def refresh_access_token(self) -> Optional[Dict]:
        """Refresh expired access token"""
        pass

class GoogleCalendarProvider(CalendarProvider):
    """Google Calendar API provider"""

    def __init__(self, credentials: Optional[Dict] = None):
        super().__init__(credentials)
        self.client_id = os.getenv('GOOGLE_CLIENT_ID')
        self.client_secret = os.getenv('GOOGLE_CLIENT_SECRET')
        # Use HTTPS for localhost to comply with Google's OAuth 2.0 policy
        default_redirect = 'https://localhost:5001/api/calendar/callback/google'
        self.redirect_uri = os.getenv('GOOGLE_REDIRECT_URI', default_redirect)

    def get_auth_url(self) -> str:
        """Get Google OAuth authorization URL"""
        from urllib.parse import urlencode

        params = {
            'client_id': self.client_id,
            'redirect_uri': self.redirect_uri,
            'response_type': 'code',
            'scope': 'https://www.googleapis.com/auth/calendar.readonly https://www.googleapis.com/auth/userinfo.email',
            'access_type': 'offline',
            'prompt': 'consent'
        }

        return f"https://accounts.google.com/o/oauth2/auth?{urlencode(params)}"

    def exchange_code_for_tokens(self, code: str) -> Optional[Dict]:
        """Exchange authorization code for tokens"""
        try:
            import requests

            data = {
                'client_id': self.client_id,
                'client_secret': self.client_secret,
                'code': code,
                'grant_type': 'authorization_code',
                'redirect_uri': self.redirect_uri
            }

            response = requests.post('https://oauth2.googleapis.com/token', data=data)

            if response.status_code == 200:
                token_data = response.json()
                return {
                    'access_token': token_data['access_token'],
                    'refresh_token': token_data.get('refresh_token'),
                    'expires_at': datetime.utcnow().timestamp() + token_data.get('expires_in', 3600),
                    'email': self._get_user_email(token_data['access_token'])
                }

        except Exception as e:
            print(f"Error exchanging code for tokens: {e}")

        return None

    def _get_user_email(self, access_token: str) -> str:
        """Get user email from access token"""
        try:
            import requests

            headers = {'Authorization': f'Bearer {access_token}'}
            response = requests.get('https://www.googleapis.com/oauth2/v2/userinfo', headers=headers)

            print(f"UserInfo API Response Status: {response.status_code}")
            
            if response.status_code == 200:
                user_data = response.json()
                print(f"UserInfo API Response: {user_data}")
                return user_data.get('email', '')
            else:
                print(f"UserInfo API Error: {response.text}")
        except Exception as e:
            print(f"Error getting user email: {e}")

        return ''

    def get_events(self, start_time: datetime, end_time: datetime) -> List[Dict]:
        """Get Google Calendar events"""
        if not self.credentials.get('access_token'):
            return []

        try:
            import requests

            headers = {'Authorization': f"Bearer {self.credentials['access_token']}"}
            params = {
                'timeMin': start_time.isoformat() + 'Z',
                'timeMax': end_time.isoformat() + 'Z',
                'singleEvents': 'true',
                'orderBy': 'startTime',
                'maxResults': 100
            }

            response = requests.get(
                'https://www.googleapis.com/calendar/v3/calendars/primary/events',
                headers=headers,
                params=params
            )

            if response.status_code == 200:
                events = response.json().get('items', [])
                return [self._convert_google_event(event) for event in events]

        except Exception as e:
            print(f"Error fetching Google Calendar events: {e}")

        return []

    def _convert_google_event(self, event: Dict) -> Dict:
        """Convert Google Calendar event to standard format"""
        # Extract meeting URL from various fields
        meeting_url = None

        # Check conferenceData
        if event.get('conferenceData', {}).get('entryPoints'):
            for entry in event['conferenceData']['entryPoints']:
                if entry.get('uri'):
                    meeting_url = entry['uri']
                    break

        # Check location field
        if not meeting_url and event.get('location'):
            location = event['location']
            if any(domain in location.lower() for domain in ['zoom.us', 'teams.microsoft.com', 'meet.google.com']):
                meeting_url = location

        # Check description
        if not meeting_url and event.get('description'):
            desc = event['description']
            # Simple URL extraction
            import re
            urls = re.findall(r'https?://[^\s<>"{}|\\^`\[\]]+', desc)
            for url in urls:
                if any(domain in url.lower() for domain in ['zoom.us', 'teams.microsoft.com', 'meet.google.com']):
                    meeting_url = url
                    break

        # Determine platform
        platform = 'other'
        if meeting_url:
            if 'zoom.us' in meeting_url.lower():
                platform = 'zoom'
            elif 'teams.microsoft.com' in meeting_url.lower():
                platform = 'teams'
            elif 'meet.google.com' in meeting_url.lower():
                platform = 'meet'

        return {
            'id': event['id'],
            'title': event.get('summary', 'Untitled Event'),
            'description': event.get('description', ''),
            'start_time': event['start'].get('dateTime', event['start'].get('date')),
            'end_time': event['end'].get('dateTime', event['end'].get('date')),
            'organizer': event.get('organizer', {}).get('email', ''),
            'attendees': [att.get('email', '') for att in event.get('attendees', [])],
            'meeting_url': meeting_url,
            'platform': platform
        }

    def refresh_access_token(self) -> Optional[Dict]:
        """Refresh Google access token"""
        if not self.credentials.get('refresh_token'):
            return None

        try:
            import requests

            data = {
                'client_id': self.client_id,
                'client_secret': self.client_secret,
                'refresh_token': self.credentials['refresh_token'],
                'grant_type': 'refresh_token'
            }

            response = requests.post('https://oauth2.googleapis.com/token', data=data)

            if response.status_code == 200:
                token_data = response.json()
                return {
                    'access_token': token_data['access_token'],
                    'expires_at': datetime.utcnow().timestamp() + token_data.get('expires_in', 3600)
                }

        except Exception as e:
            print(f"Error refreshing Google token: {e}")

        return None

class OutlookCalendarProvider(CalendarProvider):
    """Microsoft Outlook/Graph API provider"""

    def __init__(self, credentials: Optional[Dict] = None):
        super().__init__(credentials)
        self.client_id = os.getenv('MICROSOFT_CLIENT_ID')
        self.client_secret = os.getenv('MICROSOFT_CLIENT_SECRET')
        self.redirect_uri = os.getenv('MICROSOFT_REDIRECT_URI')

    def get_auth_url(self) -> str:
        """Get Microsoft OAuth authorization URL"""
        from urllib.parse import urlencode

        params = {
            'client_id': self.client_id,
            'response_type': 'code',
            'redirect_uri': self.redirect_uri,
            'scope': 'https://graph.microsoft.com/Calendars.Read offline_access',
            'response_mode': 'query'
        }

        return f"https://login.microsoftonline.com/common/oauth2/v2.0/authorize?{urlencode(params)}"

    def exchange_code_for_tokens(self, code: str) -> Optional[Dict]:
        """Exchange authorization code for tokens"""
        try:
            import requests

            data = {
                'client_id': self.client_id,
                'client_secret': self.client_secret,
                'code': code,
                'grant_type': 'authorization_code',
                'redirect_uri': self.redirect_uri,
                'scope': 'https://graph.microsoft.com/Calendars.Read offline_access'
            }

            response = requests.post('https://login.microsoftonline.com/common/oauth2/v2.0/token', data=data)

            if response.status_code == 200:
                token_data = response.json()
                return {
                    'access_token': token_data['access_token'],
                    'refresh_token': token_data.get('refresh_token'),
                    'expires_at': datetime.utcnow().timestamp() + token_data.get('expires_in', 3600),
                    'email': self._get_user_email(token_data['access_token'])
                }

        except Exception as e:
            print(f"Error exchanging code for tokens: {e}")

        return None

    def _get_user_email(self, access_token: str) -> str:
        """Get user email from access token"""
        try:
            import requests

            headers = {'Authorization': f'Bearer {access_token}'}
            response = requests.get('https://graph.microsoft.com/v1.0/me', headers=headers)

            if response.status_code == 200:
                return response.json().get('mail', response.json().get('userPrincipalName', ''))
        except:
            pass

        return ''

    def get_events(self, start_time: datetime, end_time: datetime) -> List[Dict]:
        """Get Microsoft Graph calendar events"""
        if not self.credentials.get('access_token'):
            return []

        try:
            import requests

            headers = {'Authorization': f"Bearer {self.credentials['access_token']}"}
            params = {
                '$filter': f"start/dateTime ge '{start_time.isoformat()}' and end/dateTime le '{end_time.isoformat()}'",
                '$orderby': 'start/dateTime',
                '$top': 100
            }

            response = requests.get(
                'https://graph.microsoft.com/v1.0/me/events',
                headers=headers,
                params=params
            )

            if response.status_code == 200:
                events = response.json().get('value', [])
                return [self._convert_outlook_event(event) for event in events]

        except Exception as e:
            print(f"Error fetching Outlook calendar events: {e}")

        return []

    def _convert_outlook_event(self, event: Dict) -> Dict:
        """Convert Outlook event to standard format"""
        meeting_url = None

        # Check onlineMeeting field
        if event.get('onlineMeeting', {}).get('joinUrl'):
            meeting_url = event['onlineMeeting']['joinUrl']

        # Check location
        if not meeting_url and event.get('location', {}).get('displayName'):
            location = event['location']['displayName']
            if any(domain in location.lower() for domain in ['zoom.us', 'teams.microsoft.com', 'meet.google.com']):
                meeting_url = location

        # Check body content
        if not meeting_url and event.get('body', {}).get('content'):
            content = event['body']['content']
            import re
            urls = re.findall(r'https?://[^\s<>"{}|\\^`\[\]]+', content)
            for url in urls:
                if any(domain in url.lower() for domain in ['zoom.us', 'teams.microsoft.com', 'meet.google.com']):
                    meeting_url = url
                    break

        # Determine platform
        platform = 'other'
        if meeting_url:
            if 'zoom.us' in meeting_url.lower():
                platform = 'zoom'
            elif 'teams.microsoft.com' in meeting_url.lower():
                platform = 'teams'
            elif 'meet.google.com' in meeting_url.lower():
                platform = 'meet'

        return {
            'id': event['id'],
            'title': event.get('subject', 'Untitled Event'),
            'description': event.get('body', {}).get('content', ''),
            'start_time': event['start']['dateTime'],
            'end_time': event['end']['dateTime'],
            'organizer': event.get('organizer', {}).get('emailAddress', {}).get('address', ''),
            'attendees': [att.get('emailAddress', {}).get('address', '') for att in event.get('attendees', [])],
            'meeting_url': meeting_url,
            'platform': platform
        }

    def refresh_access_token(self) -> Optional[Dict]:
        """Refresh Microsoft access token"""
        if not self.credentials.get('refresh_token'):
            return None

        try:
            import requests

            data = {
                'client_id': self.client_id,
                'client_secret': self.client_secret,
                'refresh_token': self.credentials['refresh_token'],
                'grant_type': 'refresh_token',
                'scope': 'https://graph.microsoft.com/Calendars.Read offline_access'
            }

            response = requests.post('https://login.microsoftonline.com/common/oauth2/v2.0/token', data=data)

            if response.status_code == 200:
                token_data = response.json()
                return {
                    'access_token': token_data['access_token'],
                    'expires_at': datetime.utcnow().timestamp() + token_data.get('expires_in', 3600)
                }

        except Exception as e:
            print(f"Error refreshing Microsoft token: {e}")

        return None

class CalendarProviderFactory:
    """Factory for creating calendar providers"""

    @staticmethod
    def create_provider(provider_type: str, credentials: Optional[Dict] = None) -> CalendarProvider:
        """Create a calendar provider instance"""
        if provider_type.lower() == 'google':
            return GoogleCalendarProvider(credentials)
        elif provider_type.lower() in ['outlook', 'microsoft']:
            return OutlookCalendarProvider(credentials)
        else:
            raise ValueError(f"Unsupported provider type: {provider_type}")
