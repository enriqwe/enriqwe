"""Synthetic activation barrier; never access deployed configuration or keys."""
import base64
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask, Request
from secret_inbox_web import install


class ActivationTests(unittest.TestCase):
    def test_absent_flag_closes_every_queue_route_before_io(self):
        self.assert_closed_before_io(None)

    def test_only_exact_approved_value_can_enable_intake(self):
        for value in ('', '0', 'false', 'true', 'TRUE', 'on', 'enabled', '01', ' 1', '1 ', '1\n', '1.0'):
            with self.subTest(flag=value):
                self.assert_closed_before_io(value)

    def test_closing_activation_preserves_existing_queue_bytes_and_messages(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            database = Path(tmp)/'queue.sqlite'
            app = Flask(__name__)
            app.secret_key = 'synthetic'
            token = 'synthetic-'+'x'*40
            install(app, lambda fn: fn, database, lambda: 'synthetic-public', lambda: token)
            client = app.test_client()
            with client.session_transaction() as session:
                session['secret_inbox_csrf'] = 'synthetic-csrf'
            headers = {'X-CSRF-Token': 'synthetic-csrf', 'Authorization': 'Bearer '+token}
            body = {'chunks': [base64.b64encode(b'x'*256).decode()]}
            with patch.dict(os.environ, {'SECRET_INBOX_ENABLED': '1'}):
                response = client.post('/api/secret-inbox/messages', json=body, headers=headers)
                self.assertEqual(response.status_code, 202)
                mid = response.get_json()['id']
            before = {p.name: p.read_bytes() for p in Path(tmp).iterdir()}
            with patch.dict(os.environ):
                os.environ.pop('SECRET_INBOX_ENABLED', None)
                for method, url in [('GET', '/secrets'), ('POST', '/api/secret-inbox/messages'),
                                    ('GET', '/api/secret-inbox/status/'+mid), ('GET', '/api/secret-inbox/pull'),
                                    ('POST', '/api/secret-inbox/ack/'+mid),
                                    ('POST', '/api/secret-inbox/terminal/'+mid+'/rejected'),
                                    ('POST', '/api/secret-inbox/terminal/'+mid+'/conflict')]:
                    with self.subTest(url=url):
                        response = client.open(url, method=method, json=body, headers=headers)
                        self.assertEqual(response.status_code, 503)
                        self.assertEqual(response.get_json(), {'error': 'unavailable'})
            self.assertEqual({p.name: p.read_bytes() for p in Path(tmp).iterdir()}, before)
            with patch.dict(os.environ, {'SECRET_INBOX_ENABLED': '1'}):
                messages = client.get('/api/secret-inbox/pull', headers=headers).get_json()['messages']
                self.assertEqual([m['id'] for m in messages], [mid])
                self.assertEqual(messages[0]['chunks'], body['chunks'])

    def assert_closed_before_io(self, value):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as tmp:
            database = Path(tmp)/'never-created'/'queue.sqlite'
            app = Flask(__name__)
            app.secret_key = 'synthetic'
            app.testing = True

            def forbidden():
                self.fail('disabled intake accessed key or token')

            install(app, lambda fn: fn, database, forbidden, forbidden)
            client = app.test_client()
            mid = 'a'*32
            routes = [('GET', '/secrets'), ('GET', '/secrets/'),
                      ('POST', '/api/secret-inbox/messages'),
                      ('GET', '/api/secret-inbox/status/'+mid),
                      ('GET', '/api/secret-inbox/pull'),
                      ('POST', '/api/secret-inbox/ack/'+mid),
                      ('POST', '/api/secret-inbox/terminal/'+mid+'/rejected')]
            with client.session_transaction() as session:
                session['secret_inbox_csrf'] = 'synthetic-csrf'
            with patch.dict(os.environ):
                os.environ.pop('SECRET_INBOX_ENABLED', None)
                if value is not None:
                    os.environ['SECRET_INBOX_ENABLED'] = value
                with patch.object(Request, 'get_json', side_effect=AssertionError('body parsed')), \
                     patch('secret_inbox_web.sqlite3.connect', side_effect=AssertionError('database opened')):
                    for method, url in routes:
                        with self.subTest(url=url):
                            response = client.open(url, method=method, data=b'not-json', content_type='application/json',
                                                   headers={'X-CSRF-Token': 'synthetic-csrf'})
                            self.assertEqual(response.status_code, 503)
                            self.assertEqual(response.get_json(), {'error': 'unavailable'})
                            self.assertEqual(response.headers['Cache-Control'], 'no-store')
                for asset in ('intake.css', 'intake.js'):
                    with client.get('/secret-inbox-assets/'+asset) as response:
                        self.assertEqual(response.status_code, 200)
            self.assertFalse(database.parent.exists())
