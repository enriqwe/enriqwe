import base64
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from flask import Flask

# Dashboard wiring is inherited from the pinned production image; no dashboard
# source is copied into this maintained service. See test_release_recipe.py.

class WebTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        enabled = patch.dict(os.environ, {'SECRET_INBOX_ENABLED': '1'})
        enabled.start()
        self.addCleanup(enabled.stop)
    def test_queue_receipt_is_correlated_durable_and_metadata_only(self):
        self.assertIsNotNone(importlib.util.find_spec('secret_inbox_web'), 'website integration missing')
        from secret_inbox_web import install
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            app = Flask(__name__); app.secret_key = 'synthetic'
            authenticated = [False]
            def admin(fn):
                from functools import wraps
                from flask import abort
                @wraps(fn)
                def wrapped(*a, **kw):
                    if not authenticated[0]: abort(403)
                    return fn(*a, **kw)
                return wrapped
            install(app, admin, Path(tmp)/'queue.sqlite', lambda: 'synthetic-public-key', lambda: 'synthetic-'+'x'*40)
            client = app.test_client()
            self.assertEqual(client.get('/secrets/').status_code,403)
            authenticated[0] = True
            with client.session_transaction() as s: s['secret_inbox_csrf']='csrf'
            chunks = [base64.b64encode(b'x'*256).decode()]
            self.assertEqual(client.post('/api/secret-inbox/messages',json={'chunks':chunks}).status_code,403)
            response=client.post('/api/secret-inbox/messages',json={'chunks':chunks},headers={'X-CSRF-Token':'csrf'})
            self.assertEqual(response.status_code,202)
            receipt=response.get_json(); mid=receipt['id']
            self.assertEqual(receipt['status'],'queued')
            status='/api/secret-inbox/status/'+mid
            self.assertEqual(client.get(status).get_json()['status'],'queued')
            self.assertEqual(client.post('/api/secret-inbox/ack/'+mid).status_code,401)
            headers={'Authorization':'Bearer '+'synthetic-'+'x'*40}
            self.assertEqual(client.get('/api/secret-inbox/pull',headers=headers).get_json()['messages'][0]['id'],mid)
            self.assertEqual(client.post('/api/secret-inbox/ack/'+mid,headers=headers).status_code,204)
            self.assertEqual(client.post('/api/secret-inbox/ack/'+mid,headers=headers).status_code,204)
            stored=client.get(status).get_json()
            self.assertEqual(stored['status'],'stored')
            self.assertEqual(set(stored),{'id','status','created_at','expires_at','stored_at'})
            self.assertEqual(client.get('/api/secret-inbox/pull',headers=headers).get_json(),{'messages':[]})
            self.assertEqual(client.post('/api/secret-inbox/ack/'+'f'*32,headers=headers).status_code,404)
            authenticated[0] = False
            self.assertEqual(client.get(status).status_code,403)
            self.assertNotIn(chunks[0].encode(), (Path(tmp)/'queue.sqlite').read_bytes())
