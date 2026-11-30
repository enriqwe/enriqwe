"""Synthetic workflow tests; no real profile/config/network access."""
import base64
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives import hashes
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

class NamedTests(unittest.TestCase):
    def test_generic_direct_envelope_preserves_utf8_and_rejects_internal_names(self):
        import secret_inbox_receiver as r
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(timezone.utc)
        for name in ['OPENAI_API_KEY', 'SECRET_INBOX_PRIVATE_KEY', 'PATH', 'HERMES_HOME', '__HERMES_SECRET_INBOX_V1']:
            value = '  café\r\n雪\n '
            raw = json.dumps({'text': json.dumps(dict(version=1, name=name, value=value, expected_revision=None), ensure_ascii=False)}, ensure_ascii=False).encode()
            chunks = [base64.b64encode(key.public_key().encrypt(raw[i:i+190], padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode() for i in range(0,len(raw),190)]
            msg = dict(id='a'*32, created_at=now.isoformat(), expires_at=(now+timedelta(minutes=15)).isoformat(), chunks=chunks)
            if name == 'OPENAI_API_KEY':
                self.assertEqual(r.decode_message(msg, key, now=now).value.encode(), value.encode())
            else:
                with self.assertRaises(r.Rejected):
                    r.decode_message(msg, key, now=now)

class BulkTests(unittest.TestCase):
    def test_bulk_contract_requires_no_mapping(self):
        from hermes_shared_inbox import SharedInboxSource
        source = SharedInboxSource()
        self.assertEqual(source.shape, 'bulk')
        self.assertNotIn('map', source.config_schema())

class DependencyTests(unittest.TestCase):
    def test_self_contained_dpapi_without_sibling_plugin_imports(self):
        import importlib.util
        self.assertIsNotNone(importlib.util.find_spec('hermes_shared_inbox.dpapi_store'))
        from hermes_shared_inbox import dpapi_store as store
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp) / 'dedicated' / 'test.dpapi'
            store.write_store(path, {'SYNTHETIC': ' value\r\n'})
            self.assertEqual(store.read_store(path), {'SYNTHETIC': ' value\r\n'})
            self.assertNotIn(b' value', path.read_bytes())

if __name__ == '__main__': unittest.main()
