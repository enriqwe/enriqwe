"""End-to-end synthetic RSA -> local DPAPI -> metadata HTTP receipt."""
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric import rsa,padding
from cryptography.hazmat.primitives import hashes
from flask import Flask
from secret_inbox_web import install
import secret_inbox_receiver as r
from hermes_shared_inbox import dpapi_store as store, SharedInboxSource

class E2ETests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        enabled = patch.dict(os.environ, {'SECRET_INBOX_ENABLED': '1'})
        enabled.start()
        self.addCleanup(enabled.stop)
    def test_transient_failure_ack_loss_restart_and_metadata_receipt(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            root=Path(tmp); dbpath=root/'server'/'queue.sqlite'; vault=r.Vault(root/'shared'/'inbox.dpapi')
            key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
            app=Flask(__name__); app.secret_key='synthetic'
            token='synthetic-'+'x'*40
            install(app,lambda fn:fn,dbpath,lambda:'synthetic-public',lambda:token)
            client=app.test_client()
            with client.session_transaction() as session: session['secret_inbox_csrf']='synthetic-csrf'
            text='OPENAI_API_KEY=synthetic-only\nTELEGRAM_BOT_TOKEN= synthetic other  '
            raw=json.dumps({'text':text}).encode()
            chunks=[base64.b64encode(key.public_key().encrypt(raw[i:i+190],padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))).decode() for i in range(0,len(raw),190)]
            queued=client.post('/api/secret-inbox/messages',json={'chunks':chunks},headers={'X-CSRF-Token':'synthetic-csrf'}).get_json()
            mid=queued['id']; url='/api/secret-inbox/status/'+mid
            class Transport:
                fail=True
                def pull(self): return client.get('/api/secret-inbox/pull',headers={'Authorization':'Bearer '+token}).get_json()['messages']
                def ack(self,mid):
                    if self.fail: raise OSError('synthetic-ack-loss')
                    self_response=client.post('/api/secret-inbox/ack/'+mid,headers={'Authorization':'Bearer '+token})
                    if self_response.status_code!=204: raise OSError('transport_failed')
            transport=Transport(); worker=r.Worker(transport,vault,key)
            with patch.object(store,'_write_store_unlocked',side_effect=OSError('synthetic-failure')):
                self.assertEqual(worker.poll(),['write_failed'])
            self.assertEqual(client.get(url).get_json()['status'],'queued')
            self.assertFalse(vault.path.exists())
            self.assertEqual(worker.poll(),['stored_ack_pending'])
            self.assertEqual(client.get(url).get_json()['status'],'queued')
            transport.fail=False
            self.assertEqual(r.Worker(transport,r.Vault(vault.path),key).poll(),['duplicate_acknowledged'])
            receipt=client.get(url).get_json()
            self.assertEqual(receipt['status'],'stored')
            self.assertEqual(set(receipt),{'id','status','created_at','expires_at','stored_at'})
            self.assertNotIn('OPENAI_API_KEY',json.dumps(receipt))
            self.assertEqual(SharedInboxSource().fetch({'file':str(vault.path)},root/'alexia').secrets,{'OPENAI_API_KEY':'synthetic-only','TELEGRAM_BOT_TOKEN':' synthetic other  '})
            # New app/connection proves durable receipt survives server restart.
            restart=Flask('restart'); restart.secret_key='synthetic'
            install(restart,lambda fn:fn,dbpath,lambda:'synthetic-public',lambda:token)
            self.assertEqual(restart.test_client().get(url).get_json(),receipt)
            with closing(sqlite3.connect(dbpath)) as db:
                row=db.execute('SELECT * FROM inbox').fetchone()
                self.assertIsNone(row[-1])
            for file in dbpath.parent.iterdir():
                content=file.read_bytes()
                self.assertNotIn(b'OPENAI_API_KEY',content)
                self.assertNotIn(b'synthetic-only',content)

    def test_corrupt_local_store_keeps_ciphertext_queued_without_terminal_or_ack(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            root = Path(tmp)
            vault = r.Vault(root/'shared'/'inbox.dpapi')
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            app = Flask(__name__); app.secret_key = 'synthetic'
            token = 'synthetic-'+'x'*40
            install(app, lambda fn: fn, root/'server'/'queue.sqlite', lambda: 'synthetic-public', lambda: token)
            client = app.test_client()
            headers = {'Authorization': 'Bearer '+token}
            with client.session_transaction() as session:
                session['secret_inbox_csrf'] = 'synthetic-csrf'
            raw = json.dumps({'text': 'OPENAI_API_KEY=synthetic-only'}).encode()
            chunks = [base64.b64encode(key.public_key().encrypt(raw[i:i+190], padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode()
                for i in range(0, len(raw), 190)]
            mid = client.post('/api/secret-inbox/messages', json={'chunks': chunks},
                              headers={'X-CSRF-Token': 'synthetic-csrf'}).get_json()['id']
            class Transport:
                def __init__(self): self.calls = []
                def pull(self):
                    return client.get('/api/secret-inbox/pull', headers=headers).get_json()['messages']
                def ack(self, mid):
                    self.calls.append(('ack', mid))
                    client.post('/api/secret-inbox/ack/'+mid, headers=headers)
                def terminal(self, mid, outcome):
                    self.calls.append(('terminal', mid, outcome))
                    client.post('/api/secret-inbox/terminal/'+mid+'/'+outcome, headers=headers)
            transport = Transport()
            queued = transport.pull()
            for corruption in ('missing_journal', 'malformed_journal', 'empty_map', 'invalid_ciphertext'):
                with self.subTest(corruption=corruption):
                    values = {'OPENAI_API_KEY': 'untracked-synthetic'}
                    if corruption == 'malformed_journal': values[r.JOURNAL] = 'invalid-json'
                    if corruption == 'empty_map': values = {}
                    store.write_store(vault.path, values)
                    if corruption == 'invalid_ciphertext':
                        vault.path.write_bytes(store.MAGIC + b'synthetic-invalid-dpapi')
                    before = vault.path.read_bytes()
                    self.assertEqual(r.Worker(transport, vault, key).poll(), ['store_integrity_failed'])
                    self.assertEqual(transport.calls, [])
                    self.assertEqual(transport.pull(), queued)
                    self.assertEqual(client.get('/api/secret-inbox/status/'+mid).get_json()['status'], 'queued')
                    self.assertEqual(vault.path.read_bytes(), before)

    def test_full_journal_retains_exact_queued_ciphertext_until_retry_has_capacity(self):
        import hashlib
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            root = Path(tmp)
            dbpath = root/'server'/'queue.sqlite'
            vault = r.Vault(root/'shared'/'inbox.dpapi')
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            app = Flask(__name__)
            app.secret_key = 'synthetic'
            token = 'synthetic-'+'x'*40
            install(app, lambda fn: fn, dbpath, lambda: 'synthetic-public', lambda: token)
            client = app.test_client()
            headers = {'Authorization': 'Bearer '+token}
            with client.session_transaction() as session:
                session['secret_inbox_csrf'] = 'synthetic-csrf'
            raw = json.dumps({'text': 'OPENAI_API_KEY=synthetic-capacity-retry'}).encode()
            chunks = [base64.b64encode(key.public_key().encrypt(raw[i:i+190], padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode()
                for i in range(0, len(raw), 190)]
            mid = client.post('/api/secret-inbox/messages', json={'chunks': chunks},
                              headers={'X-CSRF-Token': 'synthetic-csrf'}).get_json()['id']
            # A fully valid, physically full scratch journal of historical receipts.
            expires = (datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
            journal = {'entries': {'GITHUB_TOKEN': {'revision': format(9999, '032x'),
                       'value_digest': hashlib.sha256(b'synthetic-existing').hexdigest()}},
                       'receipts': {format(i, '032x'): {'digest': '0'*64,
                                    'names': ['GITHUB_TOKEN'], 'expires_at': expires}
                                    for i in range(10000)}}
            self.assertNotIn(mid, journal['receipts'])
            values = {'GITHUB_TOKEN': 'synthetic-existing', r.JOURNAL: json.dumps(journal)}
            store.write_store(vault.path, values)
            r.validate_store(store.read_store(vault.path))
            before_vault = vault.path.read_bytes()

            class Transport:
                def __init__(self): self.calls = []
                def pull(self, *, message_id):
                    return client.get('/api/secret-inbox/pull', query_string={'id': message_id},
                                      headers=headers).get_json()['messages']
                def ack(self, target):
                    self.calls.append(('ack', target))
                    response = client.post('/api/secret-inbox/ack/'+target, headers=headers)
                    if response.status_code != 204:
                        raise OSError('synthetic-ack-failed')
                def terminal(self, target, outcome):
                    self.calls.append(('terminal', target, outcome))
                    response = client.post('/api/secret-inbox/terminal/'+target+'/'+outcome, headers=headers)
                    if response.status_code != 204:
                        raise OSError('synthetic-terminal-failed')

            def row():
                with closing(sqlite3.connect(dbpath)) as db:
                    return db.execute('SELECT * FROM inbox WHERE id=?', (mid,)).fetchone()

            transport = Transport()
            before_row = row()
            before_pull = transport.pull(message_id=mid)
            self.assertIsNotNone(before_row[-1])
            outcomes = r.Worker(transport, vault, key).poll(message_id=mid)
            self.assertEqual(row(), before_row, 'resource exhaustion must not delete queued ciphertext')
            self.assertEqual(outcomes, ['journal_capacity_exhausted'])
            self.assertEqual(transport.calls, [])
            self.assertEqual(transport.pull(message_id=mid), before_pull)
            self.assertEqual(client.get('/api/secret-inbox/status/'+mid).get_json()['status'], 'queued')
            self.assertEqual(vault.path.read_bytes(), before_vault)
            # Fixture-only capacity release: production code must not prune any ID.
            with store.edit_store(vault.path) as saved:
                retained = json.loads(saved[r.JOURNAL])
                del retained['receipts'][format(0, '032x')]
                saved[r.JOURNAL] = json.dumps(retained)
            self.assertEqual(r.Worker(transport, r.Vault(vault.path), key).poll(message_id=mid),
                             ['stored_acknowledged'])
            self.assertEqual(transport.calls, [('ack', mid)])
            self.assertEqual(client.get('/api/secret-inbox/status/'+mid).get_json()['status'], 'stored')
            self.assertIsNone(row()[-1])
            saved = store.read_store(vault.path)
            self.assertEqual(saved['OPENAI_API_KEY'], 'synthetic-capacity-retry')
            self.assertEqual(saved['GITHUB_TOKEN'], 'synthetic-existing')
            final = json.loads(saved[r.JOURNAL])
            self.assertEqual(final['receipts'], {**retained['receipts'],
                                              mid: final['receipts'][mid]})
            self.assertEqual(final['entries']['OPENAI_API_KEY']['revision'], mid)

    def test_expired_queue_never_becomes_stored_and_unknown_ack_cannot_mint_receipt(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            dbpath=Path(tmp)/'queue.sqlite'
            app=Flask(__name__); app.secret_key='synthetic'
            token='synthetic-'+'x'*40
            install(app,lambda fn:fn,dbpath,lambda:'synthetic',lambda:token)
            client=app.test_client(); headers={'Authorization':'Bearer '+token}
            with client.session_transaction() as session: session['secret_inbox_csrf']='csrf'
            response=client.post('/api/secret-inbox/messages',json={'chunks':[base64.b64encode(b'x'*256).decode()]},headers={'X-CSRF-Token':'csrf'})
            mid=response.get_json()['id']
            with closing(sqlite3.connect(dbpath)) as db,db:
                db.execute("UPDATE inbox SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",(mid,))
            self.assertEqual(client.get('/api/secret-inbox/status/'+mid).get_json()['status'],'expired')
            self.assertEqual(client.post('/api/secret-inbox/ack/'+mid,headers=headers).status_code,409)
            self.assertEqual(client.post('/api/secret-inbox/ack/'+'f'*32,headers=headers).status_code,404)
