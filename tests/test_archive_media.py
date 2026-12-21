import base64
import hashlib
import unittest
from unittest.mock import Mock

from archive_collector.collector import Collector
from archive_collector.finance_sdk import ArchiveError


class ArchiveMediaTests(unittest.TestCase):
    def test_collector_downloads_after_cursor_commit(self):
        client, sdk = Mock(), Mock()
        content = b'A\x00BCD'
        sdk.download_media.return_value = content
        sdk.fetch.return_value = []
        client.bound_stream.return_value = {'cursor': 10, 'supports_file_media': True}
        client.request.side_effect = [
            {'cursor': 10},
            {'events': [{'id': 12, 'file': {'sdkfileid': 'media-id', 'filesize': len(content),
                                          'md5sum': hashlib.md5(content).hexdigest()}}]}, {'attached': True}]
        result = Collector(sdk, client, 3, 'test-corp').cycle()
        self.assertEqual(result['media_completed'], 1)
        calls = client.request.call_args_list
        self.assertEqual(calls[0].args[1], '/3/batch')
        self.assertEqual(calls[2].args[1], '/3/events/12/media')
        self.assertEqual(base64.b64decode(calls[2].args[2]['content_base64']), content)

    def test_failed_media_does_not_lose_committed_text_cursor(self):
        client, sdk = Mock(), Mock()
        sdk.fetch.return_value = []
        client.bound_stream.return_value = {'cursor': 10, 'supports_file_media': True}
        sdk.download_media.side_effect = ArchiveError('download failed')
        client.request.side_effect = [{'cursor': 10},
            {'events': [{'id': 12, 'file': {'sdkfileid': 'media-id'}}]}, {'pending': True}]
        result = Collector(sdk, client, 3, 'test-corp').cycle()
        self.assertEqual(result['cursor'], 10)
        self.assertEqual(result['media_pending_errors'], 1)
        self.assertTrue(client.request.call_args.args[2]['download_failed'])

    def test_md5_mismatch_is_not_uploaded_as_valid_file(self):
        client, sdk = Mock(), Mock()
        sdk.download_media.return_value = b'changed'
        client.request.side_effect = [{'events': [{'id': 12, 'file': {'sdkfileid': 'id', 'md5sum': '0' * 32}}]}, {'pending': True}]
        result = Collector(sdk, client, 3, 'test-corp').sync_media()
        self.assertEqual(result['media_completed'], 0)
        self.assertNotIn('content_base64', client.request.call_args.args[2])


if __name__ == '__main__':
    unittest.main()
