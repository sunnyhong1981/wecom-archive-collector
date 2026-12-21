"""Persist encrypted official envelopes before advancing the remote cursor."""
import hashlib
import json
import os
from pathlib import Path
import tempfile


def persist_envelopes(directory, entries):
    if not directory:
        return
    for envelope in entries:
        seq, msgid = envelope.get('seq'), envelope.get('msgid')
        if type(seq) is not int or seq < 1 or not isinstance(msgid, str) or not msgid:
            raise ValueError('Invalid archive envelope identity; cursor unchanged')
        parent = Path(directory) / ('%010d' % (seq // 10000))
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = '%020d-%s.json' % (seq, hashlib.sha256(msgid.encode()).hexdigest())
        target = parent / name
        payload = (json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                              separators=(',', ':')) + '\n').encode()
        if target.exists():
            if target.read_bytes() != payload:
                raise ValueError('Archive journal identity conflict; cursor unchanged')
            continue
        fd, temporary = tempfile.mkstemp(prefix='.' + name, dir=str(parent))
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            directory_fd = os.open(str(parent), os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
