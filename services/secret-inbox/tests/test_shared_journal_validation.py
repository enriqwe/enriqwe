"""Synthetic locked snapshots must pass one policy before writes or injection."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hermes_shared_inbox import JOURNAL, SharedInboxSource, dpapi_store as store
from hermes_shared_inbox.journal import validate_store
import secret_inbox_receiver as r


def synthetic_snapshot(now):
    mid = 'a' * 32
    pending = {'OPENAI_API_KEY': 'synthetic-first',
               'INBOX_' + mid.upper(): 'synthetic-opaque'}
    journal = {
        'entries': {name: {'revision': mid,
                           'value_digest': hashlib.sha256(value.encode()).hexdigest()}
                    for name, value in pending.items()},
        'receipts': {mid: {'digest': 'c' * 64, 'names': list(pending),
                           'expires_at': (now + timedelta(minutes=15)).isoformat()}},
    }
    return {**pending, JOURNAL: json.dumps(journal)}


def assert_nonterminal(test, path, now):
    before = path.read_bytes()
    vault = r.Vault(path)
    for mid in ('a' * 32, 'b' * 32):
        message = {'id': mid, 'expires_at': (now + timedelta(minutes=15)).isoformat()}
        delivery = r.Delivery('GITHUB_TOKEN', 'synthetic-new')
        with test.subTest(mid=mid, boundary='receipt'):
            with test.assertRaises(r.StoreIntegrityError):
                vault.receipt(mid)
        with test.subTest(mid=mid, boundary='commit'):
            with test.assertRaises(r.StoreIntegrityError):
                vault.commit(message, delivery, now)

        class Transport:
            def __init__(self):
                self.acked = []
                self.terminal_calls = []
            def pull(self): return [message]
            def ack(self, mid): self.acked.append(mid)
            def terminal(self, mid, outcome): self.terminal_calls.append((mid, outcome))

        transport = Transport()
        with test.subTest(mid=mid, boundary='worker'):
            with patch.object(r, 'decode_message', return_value=delivery):
                outcomes = r.Worker(transport, vault, None, clock=lambda: now).poll()
            test.assertEqual(transport.acked, [])
            test.assertEqual(transport.terminal_calls, [])
            test.assertEqual(outcomes, ['store_integrity_failed'])
        test.assertEqual(path.read_bytes(), before)


class SharedJournalTests(unittest.TestCase):
    def test_outer_json_rejects_duplicates_and_constants_with_safe_error(self):
        payloads = [
            b'{"OPENAI_API_KEY":"synthetic","OPENAI_API_KEY":"synthetic"}',
            b'{"OPENAI_API_KEY":"synthetic","OPENAI_API_\\u004bEY":"synthetic"}',
            b'{"__HERMES_SECRET_INBOX_V1":"{}","__HERMES_SECRET_INBOX_V1":"{}"}',
            *[('{"synthetic-sensitive-key":' + token + '}').encode()
              for token in ('NaN', 'Infinity', '-Infinity')],
        ]
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp) / 'inbox.dpapi'
            path.write_bytes(store.MAGIC + b'synthetic-ciphertext')
            for index, plain in enumerate(payloads):
                with self.subTest(case=index), patch.object(store.dpapi, 'unprotect', return_value=plain):
                    with self.assertRaises(store.StoreFormatError) as caught:
                        store.read_store(path)
                    self.assertEqual(str(caught.exception), 'invalid_store_json')
                    self.assertIsNone(caught.exception.__cause__)
                    self.assertTrue(caught.exception.__suppress_context__)

    def test_duplicate_outer_store_never_injects_or_acknowledges(self):
        now = datetime.now(timezone.utc)
        values = synthetic_snapshot(now)
        validate_store(values)
        # Duplicate survives decryption but ordinary json.loads silently hides it.
        plain = ('{"OPENAI_API_KEY":"synthetic-shadow",' + json.dumps(values)[1:]).encode()
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp) / 'shared' / 'inbox.dpapi'
            path.parent.mkdir()
            path.write_bytes(store.MAGIC + b'synthetic-ciphertext')
            with patch.object(store.dpapi, 'unprotect', return_value=plain), \
                    patch.object(store, '_write_store_unlocked', side_effect=AssertionError('unexpected_store_write')):
                with self.subTest(boundary='plugin'):
                    result = SharedInboxSource().fetch({'file': str(path)}, Path(tmp) / 'profile')
                    self.assertFalse(bool(result.secrets), 'invalid snapshot injected values')
                assert_nonterminal(self, path, now)

    def test_foreign_opaque_receipt_never_injects_or_acknowledges(self):
        now = datetime.now(timezone.utc)
        values = synthetic_snapshot(now)
        journal = validate_store(values)
        other = 'b' * 32
        other_name = 'INBOX_' + other.upper()
        values[other_name] = 'synthetic-other-opaque'
        journal['entries'][other_name] = {
            'revision': other,
            'value_digest': hashlib.sha256(values[other_name].encode()).hexdigest(),
        }
        journal['receipts'][other] = {
            'digest': 'd' * 64, 'names': [other_name],
            'expires_at': (now + timedelta(minutes=15)).isoformat(),
        }
        values[JOURNAL] = json.dumps(journal)
        # Both correctly bound opaque entries/receipts are accepted first.
        validate_store(values)
        # B retains its correct membership but also claims A's opaque entry.
        journal['receipts'][other]['names'].append('INBOX_' + 'A' * 32)
        values[JOURNAL] = json.dumps(journal)
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp) / 'shared' / 'inbox.dpapi'
            path.parent.mkdir()
            path.write_bytes(store.MAGIC + b'synthetic-ciphertext')
            with patch.object(store.dpapi, 'unprotect', return_value=json.dumps(values).encode()), \
                    patch.object(store, '_write_store_unlocked', side_effect=AssertionError('unexpected_store_write')):
                with self.subTest(boundary='canonical'):
                    with self.assertRaisesRegex(ValueError, '^store_integrity_failed$'):
                        validate_store(values)
                with self.subTest(boundary='plugin'):
                    result = SharedInboxSource().fetch({'file': str(path)}, Path(tmp) / 'profile')
                    self.assertFalse(bool(result.secrets), 'invalid snapshot injected values')
                assert_nonterminal(self, path, now)

    def test_inconsistent_journals_never_inject_any_entry(self):
        now = datetime.now(timezone.utc)
        mid = 'a' * 32
        other = 'b' * 32
        opaque = 'INBOX_' + mid.upper()
        pending = {'OPENAI_API_KEY': 'synthetic-first', opaque: 'synthetic-opaque'}
        journal = {
            'entries': {name: {'revision': mid,
                               'value_digest': hashlib.sha256(value.encode()).hexdigest()}
                        for name, value in pending.items()},
            'receipts': {mid: {'digest': 'c' * 64, 'names': list(pending),
                               'expires_at': (now + timedelta(minutes=15)).isoformat()}},
        }
        mutations = {
            'receipt_not_mapping': lambda j: j['receipts'].__setitem__(mid, []),
            'receipt_missing_field': lambda j: j['receipts'][mid].pop('digest'),
            'receipt_extra_field': lambda j: j['receipts'][mid].__setitem__('extra', True),
            'receipt_digest_type': lambda j: j['receipts'][mid].__setitem__('digest', None),
            'receipt_digest_format': lambda j: j['receipts'][mid].__setitem__('digest', 'invalid'),
            'receipt_names_type': lambda j: j['receipts'][mid].__setitem__('names', 'OPENAI_API_KEY'),
            'receipt_names_empty': lambda j: j['receipts'][mid].__setitem__('names', []),
            'receipt_names_unknown': lambda j: j['receipts'][mid].__setitem__('names', ['HF_TOKEN']),
            'receipt_names_duplicate': lambda j: j['receipts'][mid]['names'].append(opaque),
            'receipt_names_non_string': lambda j: j['receipts'][mid]['names'].append(1),
            'receipt_expiry_type': lambda j: j['receipts'][mid].__setitem__('expires_at', None),
            'receipt_expiry_format': lambda j: j['receipts'][mid].__setitem__('expires_at', 'invalid'),
            'receipt_expiry_naive': lambda j: j['receipts'][mid].__setitem__('expires_at', '2026-01-01T00:00:00'),
            'receipt_expiry_non_utc': lambda j: j['receipts'][mid].__setitem__('expires_at', '2026-01-01T00:00:00+01:00'),
            'invalid_entry_revision': lambda j: j['entries'][opaque].__setitem__('revision', 'invalid'),
            'opaque_revision_mismatch': lambda j: j['entries'][opaque].__setitem__('revision', other),
            'current_receipt_omits_entry': lambda j: j['receipts'][mid].__setitem__('names', [opaque]),
        }
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            path = Path(tmp) / 'shared' / 'inbox.dpapi'
            vault = r.Vault(path)
            for label, mutate in mutations.items():
                with self.subTest(corruption=label):
                    corrupt = deepcopy(journal)
                    mutate(corrupt)
                    values = {**pending, JOURNAL: json.dumps(corrupt)}
                    store.write_store(path, values)
                    before = path.read_bytes()
                    # The receiver already rejects these snapshots; the plugin must too.
                    with self.assertRaises(r.StoreIntegrityError):
                        vault.receipt(mid)
                    with self.assertRaises(r.StoreIntegrityError):
                        vault.commit({'id': other,
                                      'expires_at': (now + timedelta(minutes=15)).isoformat()},
                                     r.Delivery('GITHUB_TOKEN', 'synthetic-new'), now)
                    result = SharedInboxSource().fetch({'file': str(path)}, Path(tmp) / 'profile')
                    # Boolean assertion deliberately never renders synthetic plaintext.
                    self.assertFalse(bool(result.secrets), 'invalid snapshot injected values')
                    self.assertEqual(path.read_bytes(), before)
