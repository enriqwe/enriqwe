"""Terminal queue outcomes carry metadata only, never plaintext or names."""
import base64
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from flask import Flask
from secret_inbox_web import install

class TerminalTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        enabled = patch.dict(os.environ, {'SECRET_INBOX_ENABLED': '1'})
        enabled.start()
        self.addCleanup(enabled.stop)
        self.tmp=tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']); self.addCleanup(self.tmp.cleanup)
        self.dbpath=Path(self.tmp.name)/'queue.sqlite'
        self.app=Flask(__name__); self.app.secret_key='synthetic'
        self.token='synthetic-'+'x'*40
        install(self.app,lambda fn:fn,self.dbpath,lambda:'synthetic',lambda:self.token)
        self.client=self.app.test_client()
        self.headers={'Authorization':'Bearer '+self.token}
        with self.client.session_transaction() as s: s['secret_inbox_csrf']='csrf'
    def enqueue(self):
        response=self.client.post('/api/secret-inbox/messages',json={'chunks':[base64.b64encode(b'x'*256).decode()]},headers={'X-CSRF-Token':'csrf'})
        self.assertEqual(response.status_code,202)
        return response.get_json()['id']
    def test_poison_oldest_ten_are_terminal_so_later_valid_message_progresses(self):
        import json
        from cryptography.hazmat.primitives.asymmetric import rsa, padding
        from cryptography.hazmat.primitives import hashes
        import secret_inbox_receiver as r
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        ids=[self.enqueue() for _ in range(10)]
        raw=json.dumps({'text':'OPENAI_API_KEY=synthetic'}).encode()
        chunks=[base64.b64encode(key.public_key().encrypt(raw,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))).decode()]
        mid=self.client.post('/api/secret-inbox/messages',json={'chunks':chunks},headers={'X-CSRF-Token':'csrf'}).get_json()['id']
        client, headers=self.client,self.headers
        class Transport:
            def pull(self): return client.get('/api/secret-inbox/pull',headers=headers).get_json()['messages']
            def terminal(self,mid,outcome):
                response=client.post('/api/secret-inbox/terminal/'+mid+'/'+outcome,headers=headers)
                if response.status_code!=204: raise OSError('transport_failed')
            def ack(self,mid):
                response=client.post('/api/secret-inbox/ack/'+mid,headers=headers)
                if response.status_code!=204: raise OSError('transport_failed')
        vault=r.Vault(Path(self.tmp.name)/'shared'/'inbox.dpapi')
        worker=r.Worker(Transport(),vault,key)
        self.assertEqual(worker.poll(),['rejected']*10)
        self.assertEqual(worker.poll(),['stored_acknowledged'])
        for poison in ids:
            self.assertEqual(client.get('/api/secret-inbox/status/'+poison).get_json()['status'],'rejected')
        self.assertEqual(client.get('/api/secret-inbox/status/'+mid).get_json()['status'],'stored')

    def test_worker_terminal_conflict_and_capacity_rejection_but_not_transient_writes(self):
        from unittest.mock import patch
        from datetime import datetime, timedelta, timezone
        import secret_inbox_receiver as r
        now=datetime.now(timezone.utc)
        msg={'id':'a'*32,'expires_at':(now+timedelta(minutes=15)).isoformat()}
        class Transport:
            reports=[]; acks=[]; fail=False
            def pull(self): return [msg]
            def terminal(self,mid,outcome):
                if self.fail: raise OSError('synthetic-network')
                self.reports.append((mid,outcome))
            def ack(self,mid): self.acks.append(mid)
        class Vault:
            failure=r.Conflict()
            def commit(self,*args): raise self.failure
        transport=Transport(); vault=Vault()
        worker=r.Worker(transport,vault,None,clock=lambda:now)
        with patch.object(r,'decode_message',return_value=r.Delivery('TOKEN','synthetic')):
            self.assertEqual(worker.poll(),['conflict'])
            self.assertEqual(transport.reports,[(msg['id'],'conflict')])
            vault.failure=r.Rejected()
            self.assertEqual(worker.poll(),['rejected'])
            self.assertEqual(transport.reports[-1],(msg['id'],'rejected'))
            transport.fail=True
            self.assertEqual(worker.poll(),['rejected_terminal_pending'])
            transport.fail=False; transport.reports.clear()
            for failure in [OSError('synthetic-write'),RuntimeError('readback_failed')]:
                vault.failure=failure
                self.assertEqual(worker.poll(),['write_failed'])
            self.assertEqual(transport.reports,[])
            self.assertEqual(transport.acks,[])

    def test_https_terminal_transport_sends_only_validated_metadata(self):
        from unittest.mock import patch
        import secret_inbox_receiver as r
        client=r.HTTPSInbox(self.token)
        with patch.object(client,'_request') as request:
            for outcome in ['rejected','conflict']:
                client.terminal('a'*32,outcome)
                request.assert_called_with('POST','/api/secret-inbox/terminal/'+'a'*32+'/'+outcome,204)
            for mid,outcome in [('../unsafe','rejected'),('a'*32,'stored'),('a'*32,'TOKEN=synthetic')]:
                with self.assertRaises(r.Rejected): client.terminal(mid,outcome)
            self.assertEqual(request.call_count,2)

    def test_terminal_reports_require_bearer_are_metadata_only_and_cannot_upgrade(self):
        for outcome in ['rejected','conflict']:
            mid=self.enqueue(); route='/api/secret-inbox/terminal/'+mid+'/'+outcome
            self.assertEqual(self.client.post(route).status_code,401)
            self.assertEqual(self.client.post(route,headers=self.headers).status_code,204)
            self.assertEqual(self.client.post(route,headers=self.headers).status_code,204)
            receipt=self.client.get('/api/secret-inbox/status/'+mid).get_json()
            self.assertEqual(receipt['status'],outcome)
            self.assertIsNone(receipt['stored_at'])
            self.assertEqual(set(receipt),{'id','status','created_at','expires_at','stored_at'})
            self.assertEqual(self.client.post('/api/secret-inbox/ack/'+mid,headers=self.headers).status_code,409)
            other='conflict' if outcome=='rejected' else 'rejected'
            self.assertEqual(self.client.post('/api/secret-inbox/terminal/'+mid+'/'+other,headers=self.headers).status_code,409)
            with closing(sqlite3.connect(self.dbpath)) as db:
                self.assertIsNone(db.execute('SELECT chunks FROM inbox WHERE id=?',(mid,)).fetchone()[0])
        self.assertEqual(self.client.get('/api/secret-inbox/pull',headers=self.headers).get_json(),{'messages':[]})
        mid=self.enqueue()
        with closing(sqlite3.connect(self.dbpath)) as db,db:
            db.execute("UPDATE inbox SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",(mid,))
        for suffix in ['ack/'+mid,'terminal/'+mid+'/rejected']:
            self.assertEqual(self.client.post('/api/secret-inbox/'+suffix,headers=self.headers).status_code,409)
        self.assertEqual(self.client.get('/api/secret-inbox/status/'+mid).get_json()['status'],'expired')
