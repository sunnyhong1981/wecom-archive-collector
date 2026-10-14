import argparse
import json
import logging
import os
from pathlib import Path
import signal
import threading

from .collector import ChatwootArchiveClient, Collector, secret_value
from .finance_sdk import FinanceSDK


def main():
    parser = argparse.ArgumentParser(description='Collect official WeCom conversation archive into Chatwoot PostgreSQL')
    parser.add_argument('--once', action='store_true', help='Collect one page and exit')
    parser.add_argument('--status', action='store_true', help='Check server cursor and status without loading the native SDK')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    client = ChatwootArchiveClient(os.environ['CHATWOOT_BASE_URL'], os.environ['CHATWOOT_ACCOUNT_ID'], secret_value('CHATWOOT_API_TOKEN'))
    staff = json.loads(os.environ.get('WECOM_ARCHIVE_STAFF_IDS', '[]'))
    stream = client.ensure_stream(os.environ['WECOM_ARCHIVE_CORP_ID'], staff)
    if args.status:
        data = client.request('GET', '/' + str(stream['id']))
        print(json.dumps(data, ensure_ascii=False))
        return
    private_keys = json.loads(Path(os.environ['WECOM_ARCHIVE_PRIVATE_KEYS_FILE']).read_text())
    sdk = FinanceSDK(os.environ['WECOM_ARCHIVE_SDK_LIBRARY'], os.environ['WECOM_ARCHIVE_CORP_ID'],
                     secret_value('WECOM_ARCHIVE_SECRET'), private_keys)
    collector = Collector(sdk, client, stream['id'])
    failures = 0
    try:
        while not stop.is_set():
            try:
                result = collector.cycle()
                logging.info('archive stream=%s cursor=%s collected=%s caught_up=%s', stream['id'], result['cursor'],
                             result['collected'], result['caught_up'])
                failures = 0
                if args.once:
                    return
                if result['caught_up']:
                    stop.wait(3)
            except Exception as error:
                # SDK response content, decrypted messages and HTTP authentication never enter logs.
                logging.error('archive cycle failed (%s); server cursor is authoritative', type(error).__name__)
                if args.once:
                    raise
                failures += 1
                stop.wait(min(30, 2 ** min(failures, 5)))
    finally:
        sdk.close()


if __name__ == '__main__':
    main()
