import os
import base64
import hashlib
import time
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
        self.session.headers.update({'api-access-token': token, 'Accept': 'application/json'})

    def request(self, method, suffix='', data=None):
        response = self.session.request(method, self.url + suffix, json=data, timeout=(5, 45), allow_redirects=False)
        if response.status_code == 409:
            raise CursorConflict('Archive cursor moved; reload it and fetch again')
        if not 200 <= response.status_code < 300:
            raise ArchiveError(f'Chatwoot archive endpoint returned HTTP {response.status_code}')
        return response.json()

    def bound_stream(self, corp_id, stream_id):
        if not corp_id or type(stream_id) is not int or stream_id < 1:
            raise ArchiveError('Invalid official stream binding')
        stream = self.request('GET', '/' + str(stream_id))
        if (not isinstance(stream, dict) or stream.get('corp_id') != corp_id
                or type(stream.get('id')) is not int or stream['id'] != stream_id
                or type(stream.get('cursor')) is not int or stream['cursor'] < 0):
            raise ArchiveError('Wrong archive corporation, stream or cursor')
        return stream


class CursorConflict(ArchiveError):
    pass


class Collector:
    def __init__(self, sdk, client, stream_id, corp_id):
        self.sdk, self.client, self.stream_id = sdk, client, stream_id
        self.corp_id = corp_id
        self.media_retries = {}

    def cycle(self):
        path = '/' + str(self.stream_id)
        stream = self.client.bound_stream(self.corp_id, self.stream_id)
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
        report = {'cursor': result['cursor'], 'collected': len(events), 'caught_up': len(envelopes) < 100}
        if stream.get('supports_file_media') is True:
            report.update(self.sync_media())
        return report

    def sync_media(self):
        path = '/' + str(self.stream_id)
        pending = self.client.request('GET', path + '/pending_media').get('events', [])
        completed, failed = 0, 0
        for event in pending[:10]:
            identity = str(event['id'])
            count, retry_at = self.media_retries.get(identity, (0, 0))
            if time.monotonic() < retry_at:
                continue
            try:
                file = event['file']
                if int(file.get('filesize', 0)) > 5 * 1024 * 1024:
                    raise ArchiveError('Official file exceeds the configured size limit')
                content = self.sdk.download_media(file['sdkfileid'])
                declared = file.get('md5sum')
                if declared and hashlib.md5(content).hexdigest().lower() != declared.lower():
                    raise ArchiveError('Official file MD5 does not match')
                if file.get('filesize') is not None and int(file['filesize']) != len(content):
                    raise ArchiveError('Official file size does not match')
                self.client.request('POST', path + '/events/' + identity + '/media', {
                    'content_base64': base64.b64encode(content).decode('ascii'),
                    'sha256': hashlib.sha256(content).hexdigest()})
                self.media_retries.pop(identity, None)
                completed += 1
            except (ArchiveError, requests.RequestException, KeyError, ValueError):
                failed += 1
                self.media_retries[identity] = (count + 1, time.monotonic() + min(60, 2 ** min(count + 1, 6)))
                # An attachment failure never rolls the text archive cursor back.
                try:
                    self.client.request('POST', path + '/events/' + identity + '/media', {'download_failed': True})
                except (ArchiveError, requests.RequestException):
                    pass
        return {'media_completed': completed, 'media_pending_errors': failed}
