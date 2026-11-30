"""Review regressions; synthetic scratch queues only, never production data."""
import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import unittest
import test_exact_id


class ReviewCapacityTests(unittest.TestCase):
    setUp = test_exact_id.ExactIDTests.setUp
    enqueue = test_exact_id.ExactIDTests.enqueue

    def test_durable_delivery_crossing_expiry_gets_receipt_and_stored_backend_ack(self):
        from unittest.mock import patch
        from cryptography.hazmat.primitives.asymmetric import rsa, padding
        from cryptography.hazmat.primitives import hashes
        import secret_inbox_receiver as receiver
        from hermes_shared_inbox import dpapi_store as store

        current = [datetime.now(timezone.utc)]

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return current[0].astimezone(tz)

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        marker = 'TEST-NOSECRET-DELAYED-WRITE'
        raw = json.dumps({'text': marker}).encode()
        chunk = base64.b64encode(key.public_key().encrypt(raw, padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode()
        with patch('secret_inbox_web.datetime', Clock):
            other = self.enqueue()
            queued = self.client.post('/api/secret-inbox/messages', json={'chunks': [chunk]},
                                      headers={'X-CSRF-Token': 'csrf'}).get_json()
            mid = queued['id']
            expires = datetime.fromisoformat(queued['expires_at'])
            with closing(sqlite3.connect(self.db)) as db:
                before = db.execute('SELECT * FROM inbox WHERE id=?', (other,)).fetchone()
            receipts = self.root / 'receipts'
            vault = receiver.Vault(self.root / 'vault' / 'shared.dpapi', receipt_dir=receipts)
            vault.clock = lambda: current[0]
            original_write = store._write_store_unlocked

            def delayed_write(path, values):
                # Time crosses expiry DURING actual native DPAPI persistence.
                current[0] = expires + timedelta(seconds=1)
                return original_write(path, values)

            client, headers = self.client, self.headers
            acked = []

            class Transport:
                def pull(self, *, message_id):
                    return client.get('/api/secret-inbox/pull?id=' + message_id,
                                      headers=headers).get_json()['messages']

                def ack(self, selected):
                    # No ACK until target-only evidence is durably readable.
                    receiver.verify_target_receipt(receipts, selected, marker)
                    response = client.post('/api/secret-inbox/ack/' + selected, headers=headers)
                    if response.status_code != 204:
                        raise receiver.TransportError()
                    acked.append(selected)

            with patch.object(store, '_write_store_unlocked', side_effect=delayed_write):
                outcomes = receiver.Worker(Transport(), vault, key,
                                          clock=lambda: current[0]).poll(message_id=mid)
            self.assertEqual(outcomes, ['stored_acknowledged'])
            self.assertEqual(acked, [mid])
            status = client.get('/api/secret-inbox/status/' + mid).get_json()
            self.assertEqual(status['status'], 'stored')
            self.assertIsNotNone(status['stored_at'])
            self.assertEqual(client.post('/api/secret-inbox/ack/' + mid, headers=headers).status_code, 204)
            self.assertTrue(receiver.verify_target_receipt(receipts, mid, marker)['marker_verified'])
            self.assertEqual(sorted(p.name for p in receipts.glob('*.dpapi')), [mid + '.dpapi'])
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(db.execute('SELECT * FROM inbox WHERE id=?', (other,)).fetchone(), before)

    def test_unscoped_pull_filters_expired_without_maintenance_mutations(self):
        target = self.enqueue()
        other = self.enqueue()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE inbox SET created_at='1999-12-31T23:45:00+00:00', "
                       "expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (other,))
            before = db.execute('SELECT * FROM inbox ORDER BY id').fetchall()
        response = self.client.get('/api/secret-inbox/pull', headers=self.headers)
        self.assertEqual([m['id'] for m in response.get_json()['messages']], [target])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT * FROM inbox ORDER BY id').fetchall(), before)

    def test_capacity_counts_every_retained_row_and_rejection_preserves_all_rows(self):
        target = self.enqueue()
        now = datetime.now(timezone.utc)
        with closing(sqlite3.connect(self.db)) as db, db:
            # Include old ciphertext and every terminal state, not just live queue.
            for i in range(198):
                state = ('queued', 'expired', 'stored', 'rejected', 'conflict')[i % 5]
                db.execute('INSERT INTO inbox VALUES (?,?,?,?,?,?)', (
                    format(i, '032x'), state,
                    (now - timedelta(days=3)).isoformat(),
                    (now - timedelta(days=2)).isoformat(), None,
                    json.dumps(['retained-synthetic-ciphertext'])))
            foreign = db.execute('SELECT * FROM inbox WHERE id!=? ORDER BY id', (target,)).fetchall()
        # The final capacity slot remains usable.
        last = self.enqueue()
        with closing(sqlite3.connect(self.db)) as db:
            before = db.execute('SELECT * FROM inbox ORDER BY id').fetchall()
        response = self.client.post('/api/secret-inbox/messages',
                                    json={'chunks': [base64.b64encode(b'x' * 256).decode()]},
                                    headers={'X-CSRF-Token': 'csrf'})
        self.assertEqual(response.status_code, 429)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT * FROM inbox ORDER BY id').fetchall(), before)
            self.assertEqual(db.execute('SELECT * FROM inbox WHERE id NOT IN (?,?) ORDER BY id',
                                        (target, last)).fetchall(), foreign)
        # Reading capacity never ACKs or processes either live ID.
        for mid in (target, last):
            self.assertEqual(self.client.get('/api/secret-inbox/status/' + mid).get_json()['status'], 'queued')
