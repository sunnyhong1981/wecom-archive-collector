import os
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

from archive_collector import __main__ as runner


class ArchiveWatchdogTests(unittest.TestCase):
    def test_progress_reaches_systemd_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            address = directory + '/notify'
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
                receiver.bind(address)
                receiver.settimeout(1)
                with patch.dict(os.environ, {'NOTIFY_SOCKET': address}):
                    runner.notify_progress()
                self.assertEqual(receiver.recv(100), b'WATCHDOG=1')

    def test_only_successful_cycle_feeds_watchdog(self):
        for failure in (False, True):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                keyfile = directory + '/keys.json'
                with open(keyfile, 'w') as file:
                    file.write('{}')
                env = {'CHATWOOT_BASE_URL': 'https://example.test', 'CHATWOOT_ACCOUNT_ID': '1',
                       'WECOM_ARCHIVE_CORP_ID': 'test', 'WECOM_ARCHIVE_PRIVATE_KEYS_FILE': keyfile,
                       'WECOM_ARCHIVE_SDK_LIBRARY': 'unused'}
                sdk = Mock()
                client = Mock()
                client.ensure_stream.return_value = {'id': 54}
                collector = Mock()
                collector.cycle.return_value = {'cursor': 5, 'collected': 1, 'caught_up': True}
                if failure:
                    collector.cycle.side_effect = ValueError('invalid page')
                with patch.dict(os.environ, env), patch('sys.argv', ['collector', '--once']), \
                     patch.object(runner, 'ChatwootArchiveClient', return_value=client), \
                     patch.object(runner, 'FinanceSDK', return_value=sdk), \
                     patch.object(runner, 'Collector', return_value=collector), \
                     patch.object(runner, 'secret_value', return_value='test'), \
                     patch.object(runner.signal, 'signal'), patch.object(runner, 'notify_progress') as notify:
                    if failure:
                        with self.assertRaises(ValueError):
                            runner.main()
                        notify.assert_not_called()
                    else:
                        runner.main()
                        notify.assert_called_once_with()
                    sdk.close.assert_called_once_with()
