import argparse
import json
import logging
import math
import os
from pathlib import Path
import signal
import threading
import socket
import traceback

from .collector import ChatwootArchiveClient, Collector, secret_value
from .finance_sdk import FinanceSDK


def notify_progress():
    """Only a fully successful cycle feeds the independent systemd watchdog."""
    address = os.environ.get('NOTIFY_SOCKET')
    if not address:
        return
    if address.startswith('@'):
        address = '\0' + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
        connection.connect(address)
        connection.sendall(b'WATCHDOG=1')


def main():
    parser = argparse.ArgumentParser(description='Collect official WeCom conversation archive into Chatwoot PostgreSQL')
    parser.add_argument('--once', action='store_true', help='Collect one page and exit')
    parser.add_argument('--status', action='store_true', help='Check server cursor and status without loading the native SDK')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    poll_seconds = float(os.environ.get('WECOM_ARCHIVE_POLL_SECONDS', '3'))
    if not math.isfinite(poll_seconds) or poll_seconds < 1:
        raise ValueError('WECOM_ARCHIVE_POLL_SECONDS must be at least 1 second')
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    client = ChatwootArchiveClient(os.environ['CHATWOOT_BASE_URL'], os.environ['CHATWOOT_ACCOUNT_ID'], secret_value('CHATWOOT_API_TOKEN'))
    corp_id = os.environ['WECOM_ARCHIVE_CORP_ID']
    stream = client.bound_stream(corp_id, int(os.environ['WECOM_ARCHIVE_STREAM_ID']))
    if args.status:
        data = {k: stream.get(k) for k in ('id', 'cursor', 'last_polled_at', 'caught_up_at')}
        print(json.dumps(data, ensure_ascii=False))
        return
    private_keys = json.loads(Path(os.environ['WECOM_ARCHIVE_PRIVATE_KEYS_FILE']).read_text())
    sdk = FinanceSDK(os.environ['WECOM_ARCHIVE_SDK_LIBRARY'], os.environ['WECOM_ARCHIVE_CORP_ID'],
                     secret_value('WECOM_ARCHIVE_SECRET'), private_keys)
    collector = Collector(sdk, client, stream['id'], corp_id)
    failures = 0
    try:
        while not stop.is_set():
            try:
                result = collector.cycle()
                logging.info('archive stream=%s cursor=%s collected=%s caught_up=%s', stream['id'], result['cursor'],
                             result['collected'], result['caught_up'])
                notify_progress()
                failures = 0
                if args.once:
                    return
                if result['caught_up']:
                    stop.wait(poll_seconds)
            except Exception as error:
                # SDK response content, decrypted messages and HTTP authentication never enter logs.
                logging.error('archive cycle failed (%s) at %s; server cursor is authoritative', type(error).__name__, ' > '.join(f'{Path(f.filename).name}:{f.name}:{f.lineno}' for f in traceback.extract_tb(error.__traceback__)))
                if args.once:
                    raise
                failures += 1
                stop.wait(min(30, 2 ** min(failures, 5)))
    finally:
        sdk.close()


if __name__ == '__main__':
    main()
