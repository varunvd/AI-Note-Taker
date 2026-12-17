"""
Calendar providers (Google Calendar, Microsoft Outlook / Graph).

All providers return events in one normalized shape:
    {id, title, description, start_time, end_time, organizer, attendees,
     meeting_url, platform, cancelled}
start_time/end_time are ISO strings with an explicit offset (or a bare date
for all-day events).
"""
import os
import re
import time
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import urlencode

import requests

from utils.logger import setup_logger

logger = setup_logger()

HTTP_TIMEOUT = 30
MEETING_DOMAINS = {
    'zoom': ('zoom.us', 'zoomgov.com'),
    'teams': ('teams.microsoft.com', 'teams.live.com'),
    'meet': ('meet.google.com',),
}
URL_RE = re.compile(r'https?://[^\s<>"\'{}|\\^`\[\]]+')


def detect_platform(url: Optional[str]) -> str:
    if url:
        lower = url.lower()
        for platform, domains in MEETING_DOMAINS.items():
            if any(d in lower for d in domains):
                return platform
    return 'other'


def find_meeting_url(*texts: Optional[str]) -> Optional[str]:
    """Return the first Zoom/Teams/Meet URL found in any of the given texts."""
    for text in texts:
        if not text:
            continue
        for url in URL_RE.findall(text):
            url = url.rstrip('.,;)>')
            if detect_platform(url) != 'other':
                return url
    return None


def default_redirect_uri(provider: str) -> str:
    base = os.getenv('PUBLIC_BASE_URL', f"http://localhost:{os.getenv('PORT', '5001')}").rstrip('/')
    return f"{base}/api/calendar/callback/{provider}"


class CalendarAPIError(Exception):
    pass


class CalendarProvider(ABC):
    name = ''

    def __init__(self, credentials: Optional[Dict] = None):
        self.credentials = credentials or {}

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def get_auth_url(self, state: Optional[str] = None) -> str: ...

    @abstractmethod
    def exchange_code_for_tokens(self, code: str) -> Optional[Dict]: ...

    @abstractmethod
    def get_events(self, start_time: datetime, end_time: datetime) -> List[Dict]: ...

    @abstractmethod
    def refresh_access_token(self) -> Optional[Dict]: ...

    def _auth_headers(self) -> Dict:
        return {'Authorization': f"Bearer {self.credentials['access_token']}"}

    @staticmethod
    def _token_payload(token_data: Dict) -> Dict:
        return {
            'access_token': token_data['access_token'],
            'refresh_token': token_data.get('refresh_token'),
            # Unix timestamp. (datetime.utcnow().timestamp() was wrong: it treats UTC as local time.)
            'expires_at': time.time() + int(token_data.get('expires_in', 3600)),
        }


class GoogleCalendarProvider(CalendarProvider):
    name = 'google'
    SCOPES = 'openid email https://www.googleapis.com/auth/calendar.readonly'
    TOKEN_URL = 'https://oauth2.googleapis.com/token'

    def __init__(self, credentials: Optional[Dict] = None):
        super().__init__(credentials)
        self.client_id = os.getenv('GOOGLE_CLIENT_ID')
        self.client_secret = os.getenv('GOOGLE_CLIENT_SECRET')
        self.redirect_uri = os.getenv('GOOGLE_REDIRECT_URI') or default_redirect_uri('google')

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def get_auth_url(self, state: Optional[str] = None) -> str:
        params = {
            'client_id': self.client_id,
            'redirect_uri': self.redirect_uri,
            'response_type': 'code',
            'scope': self.SCOPES,
            'access_type': 'offline',
            'prompt': 'consent',          # always return a refresh token
            'include_granted_scopes': 'true',
        }
        if state:
            params['state'] = state
        return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"

    def exchange_code_for_tokens(self, code: str) -> Optional[Dict]:
        response = requests.post(self.TOKEN_URL, timeout=HTTP_TIMEOUT, data={
            'client_id': self.client_id,
            'client_secret': self.client_secret,
            'code': code,
            'grant_type': 'authorization_code',
            'redirect_uri': self.redirect_uri,
        })
        if response.status_code != 200:
            logger.error(f"Google token exchange failed: {response.status_code} {response.text}")
            return None
        token_data = response.json()
        creds = self._token_payload(token_data)
        creds['email'] = self._get_user_email(token_data['access_token'])
        return creds

    def _get_user_email(self, access_token: str) -> str:
        response = requests.get('https://openidconnect.googleapis.com/v1/userinfo', timeout=HTTP_TIMEOUT,
                                headers={'Authorization': f'Bearer {access_token}'})
        if response.status_code == 200:
            return response.json().get('email', '')
        logger.error(f"Google userinfo failed: {response.status_code} {response.text}")
        return ''

    def get_events(self, start_time: datetime, end_time: datetime) -> List[Dict]:
        params = {
            'timeMin': start_time.isoformat(timespec='seconds') + 'Z',
            'timeMax': end_time.isoformat(timespec='seconds') + 'Z',
            'singleEvents': 'true',
            'orderBy': 'startTime',
            'maxResults': 250,
            'showDeleted': 'true',
        }
        events: List[Dict] = []
        while True:
            response = requests.get('https://www.googleapis.com/calendar/v3/calendars/primary/events',
                                    headers=self._auth_headers(), params=params, timeout=HTTP_TIMEOUT)
            if response.status_code != 200:
                raise CalendarAPIError(f"Google Calendar {response.status_code}: {response.text[:300]}")
            body = response.json()
            events.extend(self._convert_event(e) for e in body.get('items', []) if e.get('start'))
            if not body.get('nextPageToken'):
                return events
            params['pageToken'] = body['nextPageToken']

    @staticmethod
    def _convert_event(event: Dict) -> Dict:
        meeting_url = event.get('hangoutLink')
        for entry in event.get('conferenceData', {}).get('entryPoints', []) or []:
            if not meeting_url and entry.get('entryPointType') == 'video' and entry.get('uri'):
                meeting_url = entry['uri']
        if not meeting_url:
            meeting_url = find_meeting_url(event.get('location'), event.get('description'))

        attendees = [a.get('email', '') for a in event.get('attendees', []) if not a.get('resource')]
        declined_by_me = any(a.get('self') and a.get('responseStatus') == 'declined'
                             for a in event.get('attendees', []))
        return {
            'id': event['id'],
            'title': event.get('summary') or 'Untitled meeting',
            'description': event.get('description', ''),
            'start_time': event['start'].get('dateTime', event['start'].get('date')),
            'end_time': event['end'].get('dateTime', event['end'].get('date')),
            'organizer': event.get('organizer', {}).get('email', ''),
            'attendees': attendees,
            'meeting_url': meeting_url,
            'platform': detect_platform(meeting_url),
            'cancelled': event.get('status') == 'cancelled' or declined_by_me,
        }

    def refresh_access_token(self) -> Optional[Dict]:
        if not self.credentials.get('refresh_token'):
            return None
        response = requests.post(self.TOKEN_URL, timeout=HTTP_TIMEOUT, data={
            'client_id': self.client_id,
            'client_secret': self.client_secret,
            'refresh_token': self.credentials['refresh_token'],
            'grant_type': 'refresh_token',
        })
        if response.status_code != 200:
            logger.error(f"Google token refresh failed: {response.status_code} {response.text}")
            return None
        return self._token_payload(response.json())


class OutlookCalendarProvider(CalendarProvider):
    name = 'outlook'
    SCOPES = 'openid email offline_access User.Read Calendars.Read'

    def __init__(self, credentials: Optional[Dict] = None):
        super().__init__(credentials)
        self.client_id = os.getenv('MICROSOFT_CLIENT_ID')
        self.client_secret = os.getenv('MICROSOFT_CLIENT_SECRET')
        self.tenant = os.getenv('MICROSOFT_TENANT', 'common')
        self.redirect_uri = os.getenv('MICROSOFT_REDIRECT_URI') or default_redirect_uri('outlook')

    @property
    def _token_url(self):
        return f'https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token'

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def get_auth_url(self, state: Optional[str] = None) -> str:
        params = {
            'client_id': self.client_id,
            'response_type': 'code',
            'redirect_uri': self.redirect_uri,
            'scope': self.SCOPES,
            'response_mode': 'query',
        }
        if state:
            params['state'] = state
        return f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/authorize?{urlencode(params)}"

    def exchange_code_for_tokens(self, code: str) -> Optional[Dict]:
        response = requests.post(self._token_url, timeout=HTTP_TIMEOUT, data={
            'client_id': self.client_id,
            'client_secret': self.client_secret,
            'code': code,
            'grant_type': 'authorization_code',
            'redirect_uri': self.redirect_uri,
            'scope': self.SCOPES,
        })
        if response.status_code != 200:
            logger.error(f"Microsoft token exchange failed: {response.status_code} {response.text}")
            return None
        token_data = response.json()
        creds = self._token_payload(token_data)
        creds['email'] = self._get_user_email(token_data['access_token'])
        return creds

    def _get_user_email(self, access_token: str) -> str:
        response = requests.get('https://graph.microsoft.com/v1.0/me', timeout=HTTP_TIMEOUT,
                                headers={'Authorization': f'Bearer {access_token}'})
        if response.status_code == 200:
            data = response.json()
            return data.get('mail') or data.get('userPrincipalName') or ''
        logger.error(f"Graph /me failed: {response.status_code} {response.text}")
        return ''

    def get_events(self, start_time: datetime, end_time: datetime) -> List[Dict]:
        # calendarView expands recurring meetings (the /events endpoint does not),
        # and the Prefer header makes Graph return times in UTC.
        url = 'https://graph.microsoft.com/v1.0/me/calendarView'
        params = {
            'startDateTime': start_time.isoformat(timespec='seconds') + 'Z',
            'endDateTime': end_time.isoformat(timespec='seconds') + 'Z',
            '$orderby': 'start/dateTime',
            '$top': 100,
            '$select': 'id,subject,bodyPreview,body,start,end,organizer,attendees,location,'
                       'onlineMeeting,isAllDay,isCancelled,responseStatus',
        }
        headers = {**self._auth_headers(), 'Prefer': 'outlook.timezone="UTC"'}
        events: List[Dict] = []
        while url:
            response = requests.get(url, headers=headers, params=params, timeout=HTTP_TIMEOUT)
            if response.status_code != 200:
                raise CalendarAPIError(f"Microsoft Graph {response.status_code}: {response.text[:300]}")
            body = response.json()
            events.extend(self._convert_event(e) for e in body.get('value', []))
            url, params = body.get('@odata.nextLink'), None
        return events

    @staticmethod
    def _convert_event(event: Dict) -> Dict:
        meeting_url = (event.get('onlineMeeting') or {}).get('joinUrl') or find_meeting_url(
            (event.get('location') or {}).get('displayName'),
            (event.get('body') or {}).get('content'),
        )
        start = event['start']['dateTime']
        end = event['end']['dateTime']
        if event.get('isAllDay'):
            start, end = start[:10], end[:10]
        else:
            start, end = start + 'Z', end + 'Z'   # Prefer: outlook.timezone="UTC"
        return {
            'id': event['id'],
            'title': event.get('subject') or 'Untitled meeting',
            'description': event.get('bodyPreview', ''),
            'start_time': start,
            'end_time': end,
            'organizer': (event.get('organizer') or {}).get('emailAddress', {}).get('address', ''),
            'attendees': [(a.get('emailAddress') or {}).get('address', '') for a in event.get('attendees', [])],
            'meeting_url': meeting_url,
            'platform': detect_platform(meeting_url),
            'cancelled': bool(event.get('isCancelled')) or
                         (event.get('responseStatus') or {}).get('response') == 'declined',
        }

    def refresh_access_token(self) -> Optional[Dict]:
        if not self.credentials.get('refresh_token'):
            return None
        response = requests.post(self._token_url, timeout=HTTP_TIMEOUT, data={
            'client_id': self.client_id,
            'client_secret': self.client_secret,
            'refresh_token': self.credentials['refresh_token'],
            'grant_type': 'refresh_token',
            'scope': self.SCOPES,
        })
        if response.status_code != 200:
            logger.error(f"Microsoft token refresh failed: {response.status_code} {response.text}")
            return None
        return self._token_payload(response.json())


class CalendarProviderFactory:
    PROVIDERS = {'google': GoogleCalendarProvider, 'outlook': OutlookCalendarProvider,
                 'microsoft': OutlookCalendarProvider}

    @classmethod
    def create_provider(cls, provider_type: str, credentials: Optional[Dict] = None) -> CalendarProvider:
        try:
            return cls.PROVIDERS[provider_type.lower()](credentials)
        except KeyError:
            raise ValueError(f"Unsupported provider type: {provider_type}")
