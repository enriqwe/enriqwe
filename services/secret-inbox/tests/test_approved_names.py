"""Exact name-policy regressions, exclusively synthetic payloads/stores."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import secret_inbox_receiver as r
from hermes_shared_inbox import JOURNAL, SharedInboxSource, dpapi_store as store
from hermes_shared_inbox.names import valid_name

APPROVED = (
    'PASSWORD', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY',
    'GITHUB_TOKEN', 'TELEGRAM_BOT_TOKEN', 'AWS_ACCESS_KEY_ID',
    'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN', 'AWS_SECURITY_TOKEN',
    'PYPI_TOKEN', 'NPM_TOKEN', 'AZURE_CLIENT_SECRET', 'GOOGLE_API_KEY',
    'HF_TOKEN', 'SSH_PRIVATE_KEY',
)


class ApprovedNameTests(unittest.TestCase):
    def test_configuration_token_flags_reject_assignments_and_json(self):
        for name in ('GENERATE_DEFAULT_TOKEN', 'GET_MEDIA_TOKEN'):
            for text in (name+'=synthetic', json.dumps({name: 'synthetic'})):
                with self.subTest(name=name, text_format=text.startswith('{')):
                    with self.assertRaises(r.Rejected):
                        r.extract_text(text, 'a'*32)

    def test_contaminated_bulk_store_injects_nothing(self):
        from agent.secret_sources import registry
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp)/'shared'/'inbox.dpapi'
            home = Path(tmp)/'synthetic-profile'
            registry.register_source(SharedInboxSource(), scope=str(home))
            scope = registry.normalize_scope(str(home))
            assert scope is not None
            self.addCleanup(lambda: registry._SCOPED_SOURCES.pop(scope, None))
            for name in ('GENERATE_DEFAULT_TOKEN', 'GET_MEDIA_TOKEN',
                         'CUSTOM_SERVICE_TOKEN', 'CUSTOM_SERVICE_API_KEY'):
                with self.subTest(name=name):
                    values = {'OPENAI_API_KEY': 'synthetic-approved', name: 'synthetic-unknown'}
                    journal = {'receipts': {}, 'entries': {
                        n: {'value_digest': hashlib.sha256(v.encode()).hexdigest()}
                        for n, v in values.items()}}
                    store.write_store(path, {**values, JOURNAL: json.dumps(journal)})
                    self.assertEqual(SharedInboxSource().fetch({'file': str(path)}, home).secrets, {})
                    env = {'EXISTING': 'unchanged'}
                    registry.apply_all({'sources': ['shared_inbox'], 'shared_inbox': {
                        'enabled': True, 'file': str(path)}}, home, environ=env)
                    self.assertEqual(env, {'EXISTING': 'unchanged'})

    def test_all_exact_approved_names_extract_commit_and_inject(self):
        for name in APPROVED:
            for text in (name+'=synthetic', json.dumps({name: 'synthetic'})):
                with self.subTest(name=name):
                    self.assertTrue(valid_name(name))
                    self.assertEqual(r.extract_text(text, 'a'*32).entries, {name: 'synthetic'})
        self.assertLessEqual(set(r.LABELS.values()), set(APPROVED))
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp)/'shared'/'inbox.dpapi'
            now = datetime.now(timezone.utc)
            msg = {'id': 'a'*32, 'expires_at': (now+timedelta(minutes=15)).isoformat()}
            expected = {name: 'synthetic' for name in APPROVED}
            r.Vault(path).commit(msg, r.extract_text(json.dumps(expected), msg['id']), now)
            self.assertEqual(SharedInboxSource().fetch({'file': str(path)}, Path(tmp)/'profile').secrets, expected)

    def test_custom_assignments_preserve_whole_text_as_opaque_inbox(self):
        for name in ('CUSTOM_SERVICE_TOKEN', 'CUSTOM_SERVICE_API_KEY',
                     'CLIENT_SECRET', 'CUSTOM_REUSE_TOKEN', 'CUSTOM_HOSTED_API_KEY'):
            for text in (name+'=  synthetic café\r\n',
                         'OPENAI_API_KEY=synthetic-known\n'+name+': synthetic custom  '):
                with self.subTest(name=name):
                    self.assertFalse(valid_name(name))
                    self.assertEqual(r.extract_text(text, 'a'*32).entries, {'INBOX_'+'A'*32: text})
            with self.assertRaises(r.Rejected):
                r.extract_text(json.dumps({name: 'synthetic'}), 'a'*32)

    def test_custom_opaque_entry_is_durably_stored_without_custom_environment_name(self):
        text = 'CUSTOM_SERVICE_TOKEN= synthetic custom  \r\nCUSTOM_SERVICE_API_KEY:other'
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp)/'shared'/'inbox.dpapi'
            now = datetime.now(timezone.utc)
            msg = {'id': 'b'*32, 'expires_at': (now+timedelta(minutes=15)).isoformat()}
            vault = r.Vault(path)
            self.assertEqual(vault.commit(msg, r.extract_text(text, msg['id']), now), 'stored')
            expected = {'INBOX_'+'B'*32: text}
            receipt = vault.receipt(msg['id'])
            self.assertIsNotNone(receipt)
            assert receipt is not None
            self.assertEqual(receipt['names'], list(expected))
            self.assertEqual(SharedInboxSource().fetch({'file': str(path)}, Path(tmp)/'profile').secrets, expected)

    def test_locked_commit_rejects_unsupported_names_before_any_write(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp)/'shared'/'inbox.dpapi'
            now = datetime.now(timezone.utc)
            msg = {'id': 'c'*32, 'expires_at': (now+timedelta(minutes=15)).isoformat()}
            for name in ('GENERATE_DEFAULT_TOKEN', 'GET_MEDIA_TOKEN', 'CUSTOM_SERVICE_TOKEN'):
                with self.subTest(name=name):
                    with self.assertRaises(r.Rejected):
                        r.Vault(path).commit(msg, r.Delivery(name, 'synthetic'), now)
                    self.assertFalse(path.exists())
