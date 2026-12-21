import base64
import ctypes
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from archive_collector.collector import ChatwootArchiveClient, Collector, CursorConflict
from archive_collector.finance_sdk import ArchiveError, FinanceSDK


@unittest.skipIf(sys.platform == 'win32', 'POSIX finance_sdk.so fixture requires a POSIX C compiler; server SDK tested on its native platform')
class ArchiveCollectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.directory = Path(cls.temp.name)
        cls.library = cls.directory / 'finance_sdk.so'
        subprocess.run(['cc', '-shared', '-fPIC', str(Path(__file__).parent / 'fixtures/finance_sdk.c'),
                        '-o', str(cls.library)], check=True, capture_output=True)
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.keyfile = cls.directory / 'v2.pem'
        cls.keyfile.write_bytes(cls.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                     serialization.NoEncryption()))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        env = patch.dict(os.environ, {'WECOM_ARCHIVE_STORE': '', 'WECOM_ARCHIVE_SDK_PROXY': ''})
        env.start()
        self.addCleanup(env.stop)
        self.sdk = FinanceSDK(self.library, 'test-corp', 'test-secret', {'2': str(self.keyfile)})
        self.addCleanup(self.sdk.close)
        self.sdk.lib.SetChatData.argtypes = [ctypes.c_char_p]
        self.sdk.lib.SetChatData(b'{"errcode":0,"chatdata":[]}')
        self.client = ChatwootArchiveClient('https://chatwoot.test', '871', 'test-token')
        self.stream = {'id': 3, 'corp_id': 'test-corp', 'cursor': 41}
        self.client.request = Mock(side_effect=lambda method, *args: self.stream if method == 'GET' else {'cursor': 42})
        self.collector = Collector(self.sdk, self.client, 3, 'test-corp')
        self.data = {'msgid': 'official-msg', 'msgtype': 'text', 'msgtime': 1791960000000, 'from': 'external-1',
                     'roomid': 'room-1', 'action': 'send', 'text': {'content': '@AI customer question'}}
        self.envelope = {'seq': 42, 'msgid': self.data['msgid'], 'publickey_ver': 2,
                         'encrypt_chat_msg': json.dumps(self.data),
                         'encrypt_random_key': base64.b64encode(self.key.public_key().encrypt(
                             b'test-session-key', padding.PKCS1v15())).decode()}

    def provide(self, envelopes):
        self.sdk.lib.SetChatData(json.dumps({'errcode': 0, 'chatdata': envelopes}).encode())

    def test_native_sdk_abi_rsa_key_version_and_batch_submission(self):
        self.provide([self.envelope])
        result = self.collector.cycle()
        self.assertEqual(result, {'cursor': 42, 'collected': 1, 'caught_up': True})
        self.client.request.assert_called_with('POST', '/3/batch', {'batch': {
            'after_seq': 41, 'caught_up': True, 'events': [{'seq': 42, 'msgid': self.data['msgid'], 'data': self.data}]}})

    def test_journal_preserves_original_envelope_on_retry_and_rejects_conflict(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, WECOM_ARCHIVE_STORE=directory):
            self.provide([self.envelope])
            self.sdk.fetch(41)
            self.sdk.fetch(41)
            [saved] = Path(directory).glob('*/*.json')
            self.assertEqual(json.loads(saved.read_text()), self.envelope)
            self.assertEqual(saved.stat().st_mode & 0o077, 0)
            self.provide([dict(self.envelope, encrypt_chat_msg='different')])
            with self.assertRaisesRegex(ValueError, 'journal identity conflict'):
                self.collector.cycle()
            self.client.request.assert_called_once_with('GET', '/3')
            self.assertEqual(json.loads(saved.read_text()), self.envelope)

    def test_journal_failure_prevents_cursor_submission(self):
        self.provide([self.envelope])
        with tempfile.NamedTemporaryFile() as file, patch.dict(os.environ, WECOM_ARCHIVE_STORE=file.name):
            with self.assertRaises(OSError):
                self.collector.cycle()
        self.client.request.assert_called_once_with('GET', '/3')

    def test_configured_proxy_is_passed_to_sdk(self):
        with patch.dict(os.environ, WECOM_ARCHIVE_SDK_PROXY='127.0.0.1:8080'):
            sdk = FinanceSDK(self.library, 'test-corp', 'test-secret', {})
            self.addCleanup(sdk.close)
        with patch.object(sdk, '_result', return_value={'errcode': 0, 'chatdata': []}) as call:
            sdk.fetch(41)
            self.assertEqual(call.call_args.args[4], b'127.0.0.1:8080')

    def test_system_event_without_chat_fields_is_retained_using_envelope_id(self):
        system = {**self.envelope, 'encrypt_chat_msg': json.dumps({'action': 'switch', 'open': True, 'user': 'staff-1'})}
        self.provide([system])
        self.collector.cycle()
        event = self.client.request.call_args.args[2]['batch']['events'][0]
        self.assertEqual(event['msgid'], self.data['msgid'])
        self.assertEqual(event['data']['action'], 'switch')

    def test_rotated_key_missing_does_not_advance_server_cursor(self):
        self.provide([{**self.envelope, 'publickey_ver': 3}])
        with self.assertRaisesRegex(ArchiveError, 'Missing RSA private key'):
            self.collector.cycle()
        self.assertEqual(self.client.request.call_count, 1)

    def test_message_id_tampering_does_not_advance_cursor(self):
        self.provide([{**self.envelope, 'msgid': 'different-id'}])
        with self.assertRaisesRegex(ArchiveError, 'does not match'):
            self.collector.cycle()
        self.assertEqual(self.client.request.call_count, 1)

    def test_decrypt_failure_does_not_skip_rest_of_page(self):
        bad_key = base64.b64encode(self.key.public_key().encrypt(b'wrong-key', padding.PKCS1v15())).decode()
        self.provide([self.envelope, {**self.envelope, 'seq': 43, 'encrypt_random_key': bad_key}])
        with self.assertRaisesRegex(ArchiveError, '10006'):
            self.collector.cycle()
        self.assertEqual(self.client.request.call_count, 1)

    def test_sdk_slices_are_freed_on_decrypt_failure(self):
        before = self.sdk.lib.FreeCount()
        self.provide([{**self.envelope, 'encrypt_random_key': base64.b64encode(
            self.key.public_key().encrypt(b'wrong-key', padding.PKCS1v15())).decode()}])
        with self.assertRaises(ArchiveError):
            self.collector.cycle()
        self.assertEqual(self.sdk.lib.FreeCount() - before, 2)

    def test_unescaped_control_character_is_preserved_and_native_slices_freed(self):
        text = json.dumps({**self.data, 'text': {'content': 'before\x0bafter'}}).replace('\\u000b', '\x0b')
        before = self.sdk.lib.FreeCount()
        self.provide([{**self.envelope, 'encrypt_chat_msg': text}])
        self.collector.cycle()
        event = self.client.request.call_args.args[2]['batch']['events'][0]
        self.assertEqual(event['data']['text']['content'], 'before\x0bafter')
        self.assertEqual(json.loads(json.dumps(event))['data'], event['data'])
        self.assertEqual(self.sdk.lib.FreeCount() - before, 2)

    def test_malformed_decrypted_json_does_not_advance_cursor(self):
        self.provide([{**self.envelope, 'encrypt_chat_msg': '{broken'}])
        before = self.sdk.lib.FreeCount()
        with self.assertRaises(json.JSONDecodeError):
            self.collector.cycle()
        self.assertEqual(self.client.request.call_count, 1)
        self.assertEqual(self.sdk.lib.FreeCount() - before, 2)

    def test_outer_sdk_envelope_remains_strict(self):
        self.sdk.lib.SetChatData(b'{"errcode":0,"chatdata":[],"unexpected":"a\x0bb"}')
        before = self.sdk.lib.FreeCount()
        with self.assertRaises(json.JSONDecodeError):
            self.collector.cycle()
        self.assertEqual(self.client.request.call_count, 1)
        self.assertEqual(self.sdk.lib.FreeCount() - before, 1)

    def test_empty_page_updates_caught_up_heartbeat(self):
        self.collector.cycle()
        self.client.request.assert_called_with('POST', '/3/batch', {'batch': {'after_seq': 41, 'caught_up': True, 'events': []}})

    def test_out_of_order_sequences_fail_before_submission(self):
        self.provide([{**self.envelope, 'seq': 41}])
        with self.assertRaisesRegex(ArchiveError, 'strictly increasing'):
            self.collector.cycle()
        self.assertEqual(self.client.request.call_count, 1)

    def test_server_cursor_is_reloaded_after_interrupted_submission(self):
        self.provide([self.envelope])
        self.client.request.side_effect = [self.stream, TimeoutError(), dict(self.stream, cursor=42), {'cursor': 42}]
        with self.assertRaises(TimeoutError):
            self.collector.cycle()
        self.provide([])
        self.collector.cycle()
        self.assertEqual(self.client.request.call_args.args[2]['batch']['after_seq'], 42)

    def test_sdk_error_does_not_mark_collector_caught_up(self):
        self.sdk.lib.SetChatData(b'{"errcode":10009,"chatdata":[]}')
        with self.assertRaisesRegex(ArchiveError, '10009'):
            self.collector.cycle()
        self.assertEqual(self.client.request.call_count, 1)

    def test_full_page_does_not_claim_backlog_is_drained(self):
        self.collector.sdk = Mock()
        self.collector.sdk.fetch.return_value = [{**self.envelope, 'seq': seq} for seq in range(42, 142)]
        self.collector.sdk.decrypt.return_value = self.data
        self.assertFalse(self.collector.cycle()['caught_up'])

    def test_insecure_remote_url_is_rejected(self):
        with self.assertRaisesRegex(ArchiveError, 'HTTPS'):
            ChatwootArchiveClient('http://server.test', '871', 'test-token')

    def test_http_cursor_conflict_is_distinct_from_failed_batch(self):
        client = ChatwootArchiveClient('http://localhost:3000', '871', 'test-token')
        client.session = Mock()
        client.session.request.return_value.status_code = 409
        with self.assertRaises(CursorConflict):
            client.request('POST', '/1/batch', {})

    def test_authentication_header_survives_reverse_proxies(self):
        client = ChatwootArchiveClient('https://chatwoot.test', '871', 'test-token')
        self.assertEqual(client.session.headers['api-access-token'], 'test-token')
        self.assertNotIn('api_access_token', client.session.headers)

    def test_server_staff_changes_do_not_block_polling_or_rewrite_stream(self):
        client = ChatwootArchiveClient('https://chatwoot.test', '871', 'test-token')
        for attrs in ({}, {'staff_user_ids': []}, {'staff_user_ids': ['new-robot']}):
            with self.subTest(attrs=attrs):
                client.request = Mock(return_value={'id': 1, 'corp_id': 'test-corp', 'cursor': 99, **attrs})
                self.assertEqual(client.bound_stream('test-corp', 1)['cursor'], 99)
                client.request.assert_called_once_with('GET', '/1')

    def test_bad_binding_fails_before_sdk_access(self):
        client = ChatwootArchiveClient('https://chatwoot.test', '871', 'test-token')
        for attrs in ({'id': 2}, {'corp_id': 'other'}, {'cursor': -1}, {'cursor': True}, {'cursor': '99'}):
            with self.subTest(attrs=attrs):
                sdk = Mock()
                client.request = Mock(return_value={'id': 1, 'corp_id': 'test-corp', 'cursor': 99, **attrs})
                with self.assertRaises(ArchiveError):
                    Collector(sdk, client, 1, 'test-corp').cycle()
                sdk.fetch.assert_not_called()
                client.request.assert_called_once_with('GET', '/1')


if __name__ == '__main__':
    unittest.main()
