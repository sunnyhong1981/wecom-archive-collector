import base64
import ctypes
import json
import logging
import os
from .archive_journal import persist_envelopes
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding


class ArchiveError(RuntimeError):
    pass


class FinanceSDK:
    """Own the official C SDK handle and release every SDK-allocated slice."""

    def __init__(self, library, corp_id, secret, private_keys):
        self.lib = ctypes.CDLL(str(Path(library).resolve()))
        self.private_keys = private_keys
        self.proxy = os.environ.get("WECOM_ARCHIVE_SDK_PROXY", "").encode()
        self.keys = {}
        signatures = {
            'NewSdk': ([], ctypes.c_void_p),
            'DestroySdk': ([ctypes.c_void_p], None),
            'Init': ([ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p], ctypes.c_int),
            'NewSlice': ([], ctypes.c_void_p),
            'FreeSlice': ([ctypes.c_void_p], None),
            'GetContentFromSlice': ([ctypes.c_void_p], ctypes.c_void_p),
            'GetSliceLen': ([ctypes.c_void_p], ctypes.c_int),
            'GetChatData': ([ctypes.c_void_p, ctypes.c_ulonglong, ctypes.c_uint,
                             ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p], ctypes.c_int),
            'DecryptData': ([ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p], ctypes.c_int),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.lib, name)
            function.argtypes, function.restype = arguments, result
        self.handle = self.lib.NewSdk()
        if not self.handle:
            raise ArchiveError('Official SDK allocation failed')
        code = self.lib.Init(self.handle, corp_id.encode(), secret.encode())
        if code:
            self.close()
            raise ArchiveError(f'Official SDK Init failed: {code}')

    def close(self):
        if self.handle:
            self.lib.DestroySdk(self.handle)
            self.handle = None

    def _result(self, operation, *arguments):
        result = self.lib.NewSlice()
        if not result:
            raise ArchiveError('Official SDK slice allocation failed')
        try:
            code = operation(*arguments, result)
            if code:
                raise ArchiveError(f'Official SDK {operation.__name__} failed: {code}')
            content = ctypes.string_at(self.lib.GetContentFromSlice(result), self.lib.GetSliceLen(result))
            try:
                return json.loads(content)
            except json.JSONDecodeError as error:
                # Official decrypted text can contain literal C0 characters in JSON
                # strings. Preserve them; the HTTP JSON serializer escapes them again.
                # Keep envelopes and all other malformed JSON fail-closed.
                if operation.__name__ != 'DecryptData' or not error.msg.startswith('Invalid control character'):
                    raise
                decoded = json.loads(content, strict=False)
                logging.warning('Normalized unescaped control characters in official decrypted JSON')
                return decoded
        finally:
            self.lib.FreeSlice(result)

    def fetch(self, after_seq, limit=100):
        result = self._result(self.lib.GetChatData, self.handle, after_seq, limit, self.proxy, b'', 20)
        if result.get('errcode') != 0:
            raise ArchiveError(f'Official archive request failed: {result.get("errcode")}')
        entries = result.get('chatdata')
        if not isinstance(entries, list):
            raise ArchiveError('Official archive response has no chatdata array')
        persist_envelopes(os.environ.get("WECOM_ARCHIVE_STORE"), entries)
        return entries

    def decrypt(self, envelope):
        version = str(envelope['publickey_ver'])
        if version not in self.private_keys:
            raise ArchiveError(f'Missing RSA private key for public key version {version}; cursor unchanged')
        if version not in self.keys:
            self.keys[version] = serialization.load_pem_private_key(Path(self.private_keys[version]).read_bytes(), password=None)
        random_key = self.keys[version].decrypt(base64.b64decode(envelope['encrypt_random_key'], validate=True), padding.PKCS1v15())
        if b'\x00' in random_key:
            raise ArchiveError('Invalid decrypted archive random key')
        data = self._result(self.lib.DecryptData, random_key, envelope['encrypt_chat_msg'].encode())
        if not isinstance(data, dict) or ('msgid' in data and data['msgid'] != envelope['msgid']):
            raise ArchiveError('Decrypted official message ID does not match its envelope')
        return data

    def download_media(self, sdkfileid, max_bytes=5 * 1024 * 1024):
        """Download binary chunks with the ABI in WeWorkFinanceSdk_C.h."""
        if not isinstance(sdkfileid, str) or not sdkfileid or '\x00' in sdkfileid:
            raise ArchiveError('Invalid official media ID')
        signatures = {
            'NewMediaData': ([], ctypes.c_void_p),
            'FreeMediaData': ([ctypes.c_void_p], None),
            'GetMediaData': ([ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
                              ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p], ctypes.c_int),
            'GetOutIndexBuf': ([ctypes.c_void_p], ctypes.c_void_p),
            'GetData': ([ctypes.c_void_p], ctypes.c_void_p),
            'GetIndexLen': ([ctypes.c_void_p], ctypes.c_int),
            'GetDataLen': ([ctypes.c_void_p], ctypes.c_int),
            'IsMediaDataFinish': ([ctypes.c_void_p], ctypes.c_int),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.lib, name)
            function.argtypes, function.restype = arguments, result
        index, chunks, total = b'', [], 0
        for _ in range(128):
            media = self.lib.NewMediaData()
            if not media:
                raise ArchiveError('Official media allocation failed')
            try:
                code = self.lib.GetMediaData(self.handle, index, sdkfileid.encode(), self.proxy, b'', 20, media)
                if code:
                    raise ArchiveError(f'Official media download failed: {code}')
                length = self.lib.GetDataLen(media)
                if length < 0 or total + length > max_bytes:
                    raise ArchiveError('Official media exceeds the configured size limit')
                chunk = ctypes.string_at(self.lib.GetData(media), length)
                chunks.append(chunk)
                total += length
                if self.lib.IsMediaDataFinish(media):
                    if total == 0:
                        raise ArchiveError('Official media is empty')
                    return b''.join(chunks)
                next_index = ctypes.string_at(self.lib.GetOutIndexBuf(media), self.lib.GetIndexLen(media))
                if not next_index or next_index == index or b'\x00' in next_index:
                    raise ArchiveError('Official media download did not advance')
                index = next_index
            finally:
                self.lib.FreeMediaData(media)
        raise ArchiveError('Official media exceeded the chunk limit')
