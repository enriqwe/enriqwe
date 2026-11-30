"""Deterministic interleavings against scratch-only native DPAPI stores."""
from contextlib import contextmanager
from datetime import timedelta
import json
import unittest

import secret_inbox_receiver as receiver
from hermes_shared_inbox import dpapi_store as store
import test_secret_inbox_receiver as receiver_tests


class CommitScopingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from cryptography.hazmat.primitives.asymmetric import rsa
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        fixture = receiver_tests.ReceiverTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.vault, self.now = fixture.vault, fixture.now

    message = receiver_tests.ReceiverTests.message

    def test_exact_commit_preserves_other_expired_receipts_and_values(self):
        vault = receiver.Vault(self.vault)
        current = self.now
        self.now = current - timedelta(hours=1)
        vault.clock = lambda: self.now
        other = self.message(name='GITHUB_TOKEN', value='TEST-NOSECRET-OTHER', mid='b' * 32)
        vault.commit(other, receiver.decode_message(other, self.key, self.now), self.now)
        before = store.read_store(self.vault)
        old_journal = json.loads(before[receiver.JOURNAL])
        self.now = current
        target = self.message(value='TEST-NOSECRET-TARGET')
        self.assertEqual(vault.commit(target, receiver.decode_message(target, self.key, self.now),
                                      self.now), 'stored')
        after = store.read_store(self.vault)
        journal = json.loads(after[receiver.JOURNAL])
        self.assertIn(other['id'], journal['receipts'])
        self.assertEqual(journal['receipts'][other['id']], old_journal['receipts'][other['id']])
        self.assertEqual(journal['entries']['GITHUB_TOKEN'], old_journal['entries']['GITHUB_TOKEN'])
        self.assertEqual(after['GITHUB_TOKEN'], before['GITHUB_TOKEN'])
        self.assertEqual(set(journal['receipts']), {other['id'], target['id']})

    def test_worker_does_not_ack_delivery_replaced_between_write_and_readback(self):
        for index, replacement in enumerate(('TEST-NOSECRET-ROTATED', 'TEST-NOSECRET-TARGET')):
            with self.subTest(same_value=index == 1):
                path = self.vault.parent / str(index) / 'shared.dpapi'
                vault = receiver.Vault(path)  # No optional per-ID evidence directory.
                competing = receiver.Vault(path)
                vault.clock = competing.clock = lambda: self.now
                target = self.message(value='TEST-NOSECRET-TARGET')
                rotated = self.message(value=replacement, expected=target['id'], mid='b' * 32)
                original_edit = vault._edit_store
                edits = []

                @contextmanager
                def interleaved_edit():
                    with original_edit() as values:
                        yield values
                    edits.append('persisted')
                    if len(edits) == 1:
                        # A real second CAS completes after unlock, before readback.
                        self.assertEqual(competing.commit(rotated, receiver.decode_message(
                            rotated, self.key, self.now), self.now), 'stored')

                vault._edit_store = interleaved_edit
                events = []

                class Transport:
                    def pull(self, *, message_id):
                        return [target] if message_id == target['id'] else []

                    def ack(self, mid):
                        events.append(('ack', mid))

                    def terminal(self, mid, outcome):
                        events.append((outcome, mid))

                outcomes = receiver.Worker(Transport(), vault, self.key,
                                          clock=lambda: self.now).poll(message_id=target['id'])
                self.assertEqual(outcomes, ['store_integrity_failed'])
                self.assertEqual(events, [])
                saved = store.read_store(path)
                journal = json.loads(saved[receiver.JOURNAL])
                self.assertEqual(saved['OPENAI_API_KEY'], replacement)
                self.assertEqual(journal['entries']['OPENAI_API_KEY']['revision'], rotated['id'])
                self.assertEqual(set(journal['receipts']), {target['id'], rotated['id']})
