"""Synthetic only: all filesystem operations confined by the runner to scratch."""
import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from flask import Flask
import secret_inbox_receiver as r
from secret_inbox_web import install

class ExactIDTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        enabled = patch.dict(os.environ, {'SECRET_INBOX_ENABLED':'1'})
        enabled.start(); self.addCleanup(enabled.stop)
        self.db = self.root/'queue.sqlite'
        self.app = Flask(__name__); self.app.secret_key='synthetic'
        self.token='synthetic-'+'x'*40
        install(self.app, lambda fn:fn, self.db, lambda:'synthetic', lambda:self.token)
        self.client=self.app.test_client()
        self.headers={'Authorization':'Bearer '+self.token}
        with self.client.session_transaction() as s: s['secret_inbox_csrf']='csrf'

    def enqueue(self):
        return self.client.post('/api/secret-inbox/messages',json={'chunks':[base64.b64encode(b'x'*256).decode()]},headers={'X-CSRF-Token':'csrf'}).get_json()['id']

    def test_exact_pull_selects_only_requested_id_without_housekeeping_other_rows(self):
        other=self.enqueue(); target=self.enqueue()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE inbox SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",(other,))
            before=db.execute('SELECT * FROM inbox WHERE id=?',(other,)).fetchone()
        response=self.client.get('/api/secret-inbox/pull?id='+target,headers=self.headers)
        self.assertEqual([x['id'] for x in response.get_json()['messages']],[target])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT * FROM inbox WHERE id=?',(other,)).fetchone(),before)
        self.assertEqual(self.client.get('/api/secret-inbox/pull?id=bad',headers=self.headers).status_code,400)
        self.assertEqual(self.client.get('/api/secret-inbox/pull?id='+target+'&id='+other,headers=self.headers).status_code,400)

    def test_enqueue_and_target_ack_preserve_existing_expired_ciphertext(self):
        other=self.enqueue()
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("UPDATE inbox SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",(other,))
            before=db.execute('SELECT * FROM inbox WHERE id=?',(other,)).fetchone()
        target=self.enqueue()
        self.assertEqual(self.client.post('/api/secret-inbox/ack/'+target,headers=self.headers).status_code,204)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT * FROM inbox WHERE id=?',(other,)).fetchone(),before)

    def test_exact_id_vertical_rsa_dpapi_receipt_ack_leaves_other_row_untouched(self):
        import json
        from cryptography.hazmat.primitives.asymmetric import rsa,padding
        from cryptography.hazmat.primitives import hashes
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        other=self.enqueue()
        marker='TEST-NOSECRET-VERTICAL'
        plain=json.dumps({'text':marker}).encode()
        chunks=[base64.b64encode(key.public_key().encrypt(plain,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))).decode()]
        mid=self.client.post('/api/secret-inbox/messages',json={'chunks':chunks},headers={'X-CSRF-Token':'csrf'}).get_json()['id']
        with closing(sqlite3.connect(self.db)) as db:
            before=db.execute('SELECT * FROM inbox WHERE id=?',(other,)).fetchone()
        client,headers=self.client,self.headers
        class Transport:
            def pull(self,*,message_id): return client.get('/api/secret-inbox/pull?id='+message_id,headers=headers).get_json()['messages']
            def ack(self,id):
                if client.post('/api/secret-inbox/ack/'+id,headers=headers).status_code!=204: raise r.TransportError()
        receipts=self.root/'receipts'
        vault=r.Vault(self.root/'vault'/'shared.dpapi',receipt_dir=receipts)
        self.assertEqual(r.Worker(Transport(),vault,key).poll(message_id=mid),['stored_acknowledged'])
        self.assertTrue(r.verify_target_receipt(receipts,mid,marker)['marker_verified'])
        status=client.get('/api/secret-inbox/status/'+mid).get_json()
        self.assertEqual(status['status'],'stored'); self.assertIsNotNone(status['stored_at'])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT * FROM inbox WHERE id=?',(other,)).fetchone(),before)

    def test_worker_rejects_entire_mismatched_response_before_any_effect(self):
        target='a'*32; events=[]
        class Transport:
            def pull(self, **kwargs):
                events.append(('pull',kwargs)); return [{'id':'b'*32}]
            def ack(self,*args): events.append('ack')
            def terminal(self,*args): events.append('terminal')
        class Vault:
            def commit(self,*args): events.append('commit')
        worker=r.Worker(Transport(),Vault(),None)
        with self.assertRaises(r.TransportError): worker.poll(message_id=target)
        self.assertEqual(events,[('pull',{'message_id':target})])

    def test_scoped_run_never_claims_empty_response_as_success(self):
        events=[]
        class Worker:
            def poll(self,**kwargs): events.append(kwargs); return []
        self.assertEqual(r.run(Worker(),once=True,message_id='a'*32,emit=lambda _:None),1)
        self.assertEqual(events,[{'message_id':'a'*32}])

    def test_cli_selector_requires_once_and_receipt_path_before_loading_credentials(self):
        argv=['--profile-home','synthetic','--vault','synthetic','--credentials','synthetic',
              '--public-key-sha256','a'*64,'--message-id','a'*32]
        with patch.object(r,'load_worker') as load:
            self.assertEqual(r.main(argv),2)
            load.assert_not_called()
        with patch.object(r,'load_worker') as load, patch.object(r,'run',return_value=1) as run:
            self.assertEqual(r.main(argv+['--once','--receipt-dir',str(self.root/'receipts')]),1)
            self.assertEqual(load.call_count,1)
            self.assertEqual(run.call_args.kwargs['message_id'],'a'*32)

    def test_https_selector_is_sent_and_wrong_response_id_is_rejected(self):
        client=r.HTTPSInbox(self.token)
        with patch.object(client,'_request',return_value={'messages':[{'id':'b'*32}]}) as request:
            with self.assertRaises(r.TransportError): client.pull(message_id='a'*32)
            request.assert_called_once_with('GET','/api/secret-inbox/pull?id='+'a'*32,200)

    def test_status_uses_timestamp_instant_not_lexical_offset_and_preserves_ciphertext(self):
        mid=self.enqueue()
        # Same instant as five minutes ago, but +14:00 sorts after UTC "now".
        expires=(datetime.now(timezone.utc)-timedelta(minutes=5)).astimezone(timezone(timedelta(hours=14))).isoformat()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('UPDATE inbox SET expires_at=? WHERE id=?',(expires,mid))
            before=db.execute('SELECT * FROM inbox WHERE id=?',(mid,)).fetchone()
        receipt=self.client.get('/api/secret-inbox/status/'+mid).get_json()
        self.assertEqual(receipt['status'],'expired')
        self.assertIsNone(receipt['stored_at'])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT * FROM inbox WHERE id=?',(mid,)).fetchone(),before)
