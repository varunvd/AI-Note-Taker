from providers.ai_summary_provider import normalize_summary
from providers.calendar_provider import GoogleCalendarProvider, OutlookCalendarProvider, find_meeting_url


def test_google_meet_link_from_hangout_link():
    e = GoogleCalendarProvider._convert_event({
        'id': '1', 'summary': 'x', 'hangoutLink': 'https://meet.google.com/abc-defg-hij',
        'start': {'dateTime': '2030-01-01T10:00:00Z'}, 'end': {'dateTime': '2030-01-01T11:00:00Z'},
        'attendees': [{'email': 'me@x.com', 'self': True, 'responseStatus': 'declined'}],
    })
    assert e['platform'] == 'meet' and e['cancelled'] is True


def test_google_skips_phone_entry_points():
    e = GoogleCalendarProvider._convert_event({
        'id': '1', 'start': {'dateTime': 'x'}, 'end': {'dateTime': 'x'},
        'conferenceData': {'entryPoints': [{'entryPointType': 'phone', 'uri': 'tel:+1555'},
                                           {'entryPointType': 'video', 'uri': 'https://zoom.us/j/1'}]},
    })
    assert e['meeting_url'] == 'https://zoom.us/j/1'


def test_outlook_times_marked_utc():
    e = OutlookCalendarProvider._convert_event({
        'id': '1', 'subject': 's', 'start': {'dateTime': '2030-01-01T10:00:00.0000000'},
        'end': {'dateTime': '2030-01-01T11:00:00.0000000'},
        'onlineMeeting': {'joinUrl': 'https://teams.microsoft.com/l/meetup-join/abc'},
    })
    assert e['start_time'].endswith('Z') and e['platform'] == 'teams'


def test_find_meeting_url_in_html():
    assert find_meeting_url('<a href="https://zoom.us/j/99?pwd=x">join</a>') == 'https://zoom.us/j/99?pwd=x'


def test_normalize_summary_handles_loose_output():
    s = normalize_summary({'summary': 'ok', 'action_items': ['do x', {'task': 'y', 'owner': 'Bo'}],
                           'sentiment': 'Mixed'})
    assert s['action_items'][0] == {'task': 'do x', 'owner': None, 'due': None}
    assert s['action_items'][1]['owner'] == 'Bo' and s['sentiment'] == 'neutral' and s['key_points'] == []
