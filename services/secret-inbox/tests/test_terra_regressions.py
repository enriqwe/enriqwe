"""Terra findings: synthetic data only, no real profile or vault access."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import secret_inbox_receiver as r
from hermes_shared_inbox import SharedInboxSource, JOURNAL, dpapi_store as store
from hermes_shared_inbox.names import valid_name


class TerraTests(unittest.TestCase):
    def test_existing_encrypted_empty_store_never_initializes_or_acknowledges(self):
        from unittest.mock import patch
        now = datetime.now(timezone.utc)
        message = {'id': 'a'*32, 'expires_at': (now+timedelta(minutes=15)).isoformat()}
        delivery = r.Delivery('OPENAI_API_KEY', 'synthetic')
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp)/'shared'/'inbox.dpapi'
            store.write_store(path, {})
            before = path.read_bytes()
            vault = r.Vault(path)
            with self.assertRaises(r.StoreIntegrityError):
                vault.commit(message, delivery, now)
            with self.assertRaises(r.StoreIntegrityError):
                vault.receipt(message['id'])
            class Transport:
                acked = []
                terminal_calls = []
                def pull(self): return [message]
                def ack(self, mid): self.acked.append(mid)
                def terminal(self, mid, outcome): self.terminal_calls.append((mid, outcome))
            transport = Transport()
            with patch.object(r, 'decode_message', return_value=delivery):
                outcomes = r.Worker(transport, vault, None, clock=lambda: now).poll()
            self.assertEqual(transport.acked, [])
            self.assertEqual(transport.terminal_calls, [])
            self.assertEqual(outcomes, ['store_integrity_failed'])
            self.assertFalse(any(outcome.startswith('stored') for outcome in outcomes))
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(store.read_store(path), {})

    def test_duplicate_unknown_labels_reject_before_opaque_fallback(self):
        for text in ('CUSTOM_SERVICE_TOKEN=first\nCUSTOM_SERVICE_TOKEN=second',
                     'Unknown label:first\r\nUnknown label:second',
                     'prose\nCUSTOM_SERVICE_TOKEN=first\nCUSTOM_SERVICE_TOKEN:second',
                     'OpenAI API Key:first\nOPENAI_API_KEY=second'):
            with self.subTest(text=text):
                with self.assertRaises(r.Rejected):
                    r.extract_text(text, 'a'*32)

    def test_corrupt_existing_store_blocks_new_and_replay_before_write_or_ack(self):
        from unittest.mock import patch
        from copy import deepcopy
        now = datetime.now(timezone.utc)
        first = {'id': 'a'*32, 'expires_at': (now+timedelta(minutes=15)).isoformat()}
        second = {**first, 'id': 'b'*32}
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp)/'shared'/'inbox.dpapi'
            vault = r.Vault(path)
            vault.commit(first, r.Delivery('OPENAI_API_KEY', 'synthetic'), now)
            original = store.read_store(path)
            for corruption in ('changed_value', 'untracked_value', 'missing_value', 'bad_digest',
                               'extra_metadata', 'bad_receipt_names', 'bad_revision', 'bad_journal_shape'):
                values = deepcopy(original)
                journal = json.loads(values[JOURNAL])
                if corruption == 'changed_value': values['OPENAI_API_KEY'] = 'out-of-band'
                if corruption == 'untracked_value': values['HF_TOKEN'] = 'out-of-band'
                if corruption == 'missing_value': del values['OPENAI_API_KEY']
                if corruption == 'bad_digest': journal['entries']['OPENAI_API_KEY']['value_digest'] = '0'*64
                if corruption == 'extra_metadata': journal['entries']['HF_TOKEN'] = deepcopy(journal['entries']['OPENAI_API_KEY'])
                if corruption == 'bad_receipt_names': journal['receipts'][first['id']]['names'] = ['HF_TOKEN']
                if corruption == 'bad_revision': journal['entries']['OPENAI_API_KEY']['revision'] = 'invalid'
                if corruption == 'bad_journal_shape': journal['unexpected'] = {}
                values[JOURNAL] = json.dumps(journal)
                store.write_store(path, values)
                before = path.read_bytes()
                for message, delivery in ((second, r.Delivery('GITHUB_TOKEN', 'new-synthetic')),
                                          (first, r.Delivery('OPENAI_API_KEY', 'synthetic'))):
                    with self.subTest(corruption=corruption, replay=message is first):
                        class Transport:
                            acked = []
                            terminal_calls = []
                            def pull(self): return [message]
                            def ack(self, mid): self.acked.append(mid)
                            def terminal(self, mid, outcome): self.terminal_calls.append((mid, outcome))
                        transport = Transport()
                        with patch.object(r, 'decode_message', return_value=delivery):
                            result = r.Worker(transport, vault, None, clock=lambda: now).poll()
                        self.assertEqual(transport.acked, [])
                        self.assertEqual(transport.terminal_calls, [])
                        self.assertEqual(result, ['store_integrity_failed'])
                        self.assertFalse(any('acknowledged' in outcome for outcome in result))
                        self.assertEqual(path.read_bytes(), before)

    def test_explicit_opaque_references_reject_but_fallback_is_message_bound(self):
        for name in ('INBOX_'+'A'*32, 'INBOX_'+'B'*32):
            for text in (name+'=synthetic', name+':synthetic',
                         json.dumps({name: 'synthetic'}),
                         json.dumps({'version': 1, 'name': name, 'value': 'synthetic', 'expected_revision': None})):
                with self.subTest(name=name, text=text):
                    with self.assertRaises(r.Rejected):
                        r.extract_text(text, 'a'*32)
        with self.assertRaises(r.Rejected):
            r.extract_text('opaque synthetic', 'not-an-id')
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp)/'shared'/'inbox.dpapi'
            now = datetime.now(timezone.utc)
            msg = {'id': 'a'*32, 'expires_at': (now+timedelta(minutes=15)).isoformat()}
            for name in ('INBOX_'+'A'*32, 'INBOX_'+'B'*32):
                with self.assertRaises(r.Rejected):
                    r.Vault(path).commit(msg, r.Delivery(name, 'forged'), now)
            self.assertFalse(path.exists())
            with self.assertRaises(r.Rejected):
                r.Vault(path).commit(msg, r.extract_text('opaque synthetic', 'b'*32), now)
            self.assertFalse(path.exists())
            delivery = r.extract_text('opaque synthetic', msg['id'])
            self.assertEqual(r.Vault(path).commit(msg, delivery, now), 'stored')
            self.assertEqual(SharedInboxSource().fetch({'file': str(path)}, Path(tmp)/'profile').secrets,
                             {'INBOX_'+'A'*32: 'opaque synthetic'})

    def test_username_never_extracts_commits_or_injects_as_identity(self):
        self.assertFalse(valid_name('USERNAME'))
        self.assertNotIn('USERNAME', r.LABELS.values())
        for text in ('USERNAME=synthetic', '{"USERNAME":"synthetic"}'):
            with self.assertRaises(r.Rejected):
                r.extract_text(text, 'a'*32)
        text = 'Username:synthetic'
        self.assertEqual(r.extract_text(text, 'a'*32).entries, {'INBOX_'+'A'*32: text})
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp)/'shared'/'inbox.dpapi'
            now = datetime.now(timezone.utc)
            message = {'id': 'a'*32, 'expires_at': (now+timedelta(minutes=15)).isoformat()}
            with self.assertRaises(r.Rejected):
                r.Vault(path).commit(message, r.Delivery('USERNAME', 'synthetic'), now)
            self.assertFalse(path.exists())
            store.write_store(path, {'USERNAME': 'synthetic', JOURNAL: json.dumps({'receipts': {}, 'entries': {}})})
            self.assertEqual(SharedInboxSource().fetch({'file': str(path)}, Path(tmp)/'profile').secrets, {})
