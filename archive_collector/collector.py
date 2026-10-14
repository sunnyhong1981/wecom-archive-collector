import os
from pathlib import Path
from urllib.parse import urlparse

import requests

from .finance_sdk import ArchiveError


def secret_value(name):
    filename = os.environ.get(name + '_FILE')
    value = Path(filename).read_text().strip() if filename else os.environ.get(name, '').strip()
    if not value:
        raise ArchiveError(f'Configure {name}_FILE or {name}')
    return value


class ChatwootArchiveClient:
    def __init__(self, base_url, account_id, token):
        parsed = urlparse(base_url)
        if parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1')):
            raise ArchiveError('Chatwoot requires HTTPS, except localhost testing')
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ArchiveError('Use a plain Chatwoot base URL without credentials or query parameters')
        self.url = base_url.rstrip('/') + '/api/v1/accounts/' + str(int(account_id)) + '/rpa_archive_streams'
        self.session = requests.Session()
        self.session.headers.update({'api_access_token': token, 'Accept': 'application/json'})

    def request(self, method, suffix='', data=None):
        response = self.session.request(method, self.url + suffix, json=data, timeout=(5, 45), allow_redirects=False)
        if response.status_code == 409:
            raise CursorConflict('Archive cursor moved; reload it and fetch again')
        if not 200 <= response.status_code < 300:
            raise ArchiveError(f'Chatwoot archive endpoint returned HTTP {response.status_code}')
        return response.json()

    def ensure_stream(self, corp_id, staff_user_ids):
        stream = self.request('POST', data={'stream': {'corp_id': corp_id, 'staff_user_ids': staff_user_ids}})
        if set(stream['staff_user_ids']) != set(staff_user_ids):
            raise ArchiveError('Configured staff IDs differ from the persisted stream; update the server settings explicitly')
        return stream


class CursorConflict(ArchiveError):
    pass


class Collector:
    def __init__(self, sdk, client, stream_id):
        self.sdk, self.client, self.stream_id = sdk, client, stream_id

    def cycle(self):
        path = '/' + str(self.stream_id)
        stream = self.client.request('GET', path)
        cursor = stream['cursor']
        envelopes = self.sdk.fetch(cursor, limit=100)
        if len(envelopes) > 100:
            raise ArchiveError('SDK returned an oversized batch; cursor unchanged')
        events = []
        previous = cursor
        for envelope in envelopes:
            seq = envelope['seq']
            if isinstance(seq, bool) or not isinstance(seq, int) or seq <= previous:
                raise ArchiveError('SDK sequences are not strictly increasing; cursor unchanged')
            events.append({'seq': seq, 'msgid': envelope['msgid'], 'data': self.sdk.decrypt(envelope)})
            previous = seq
        # Decode the entire page before submitting it. A bad or rotated key cannot skip a message.
        result = self.client.request('POST', path + '/batch', {
            'batch': {'after_seq': cursor, 'caught_up': len(envelopes) < 100, 'events': events}})
        return {'cursor': result['cursor'], 'collected': len(events), 'caught_up': len(envelopes) < 100}
