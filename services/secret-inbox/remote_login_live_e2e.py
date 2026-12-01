"""Real Chromium + real Hermes autofill, synthetic-only end-to-end remote ingress.

Every HTTP(S) browser request is intercepted into an isolated Flask test app.
The browser sees the exact authorized HTTPS origin; NO production request is sent.
Run with installed Hermes source on PYTHONPATH and Playwright + Edge installed.
"""
import contextlib
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import tempfile
from urllib.parse import urlsplit


def main():
    scratch = Path(os.environ['TMPDIR']).resolve()
    with tempfile.TemporaryDirectory(dir=scratch, prefix='login-e2e-') as tmp:
        home = Path(tmp)/'techie'
        home.mkdir()
        os.environ['HERMES_HOME'] = str(home)
        os.environ['SECRET_INBOX_ENABLED'] = '1'
        # Import AFTER selecting an isolated home, never inspect the live vault.
        from flask import Flask, request, redirect
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from playwright.sync_api import sync_playwright, expect
        import re
        from profile_login_vault import ProfileLoginVault
        from tools.browser_supervisor import SUPERVISOR_REGISTRY
        from tools import browser_vault_tool as bvt
        from agent.redact import redact_registered_vault_values
        from secret_inbox_web import install
        from secret_inbox_receiver import Worker, run
        from browser_login_inbox import BrowserLoginVault, DeliveryRouter

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = key.public_key().public_bytes(serialization.Encoding.PEM,
                          serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        password = 'SYNTHETIC-' + secrets.token_hex(24)
        identifier = 'fixture@example.invalid'
        app = Flask(__name__)
        app.secret_key = secrets.token_hex(32)
        token = secrets.token_hex(32)
        install(app, lambda f:f, Path(tmp)/'queue.sqlite', lambda:public, lambda:token)
        signed_in = []

        @app.route('/login', methods=['GET', 'POST'])
        def login():
            if request.method == 'POST':
                ok = hmac.compare_digest(request.form.get('password', ''), password)
                ok = ok and request.form.get('email') == identifier
                signed_in.append(ok)
                return redirect('/success') if ok else ('failed', 401)
            return '<form method="post"><input name="email" type="email" autocomplete="username"><input name="password" type="password" autocomplete="current-password"><button>Login</button></form>'

        @app.get('/success')
        def success():
            return '<h1>Synthetic authenticated</h1>'

        client = app.test_client()
        headers = {'Authorization': 'Bearer '+token}
        requests = []
        class Transport:
            def pull(self, *, message_id):
                requests.append(message_id)
                return client.get('/api/secret-inbox/pull?id='+message_id, headers=headers).json['messages']
            def ack(self, mid):
                assert client.post('/api/secret-inbox/ack/'+mid, headers=headers).status_code == 204
            def terminal(self, *args):
                raise AssertionError('unexpected terminal')
        (home/'config.yaml').write_text('vault: {key_storage: file}', encoding='utf-8')
        native = ProfileLoginVault(home)
        inbox = BrowserLoginVault(native, home/'browser-login-inbox'/'receipts')
        # Routing must never send a login into the bulk environment store.
        class NoEnvironment:
            def commit(self, *args):
                raise AssertionError('login leaked into environment store')
        worker = Worker(Transport(), DeliveryRouter(NoEnvironment(), inbox), key)
        enqueue_ids = []
        intercepted = []
        logs = io.StringIO()
        task = 'synthetic-remote-login'
        with sync_playwright() as pw:
            context = pw.chromium.launch_persistent_context(str(Path(tmp)/'chromium'),
                channel='msedge', headless=True,
                args=['--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1'])
            try:
                def route_handler(route):
                    req = route.request
                    parts = urlsplit(req.url)
                    # No fallback/continue: even an unexpected request cannot reach production.
                    if parts.scheme != 'https' or parts.netloc not in ('enriqwe.es', 'wrong.example.invalid'):
                        route.abort(); return
                    path = parts.path + (('?'+parts.query) if parts.query else '')
                    body = req.post_data or ''
                    if parts.path != '/login':
                        assert password not in body and identifier not in body
                    intercepted.append((parts.netloc, parts.path, req.method))
                    result = client.open(path, method=req.method, data=body,
                        headers={k:v for k,v in req.headers.items() if k.lower() not in ('host','cookie','content-length')},
                        base_url='https://enriqwe.es')
                    if parts.path == '/api/secret-inbox/messages' and result.status_code == 202:
                        enqueue_ids.append(result.json['id'])
                    route.fulfill(status=result.status_code, body=result.data,
                        headers={k:v for k,v in result.headers.items() if k.lower() not in ('content-length','set-cookie')})
                context.route('**/*', route_handler)
                page = context.pages[0]
                page.goto('https://enriqwe.es/secrets/')
                page.locator('#login-identifier').fill(identifier)
                page.locator('#login-password').fill(password)
                page.locator('#submit').click()
                expect(page.locator('#status')).to_contain_text('ID:')
                assert len(enqueue_ids) == 1
                mid = enqueue_ids[0]
                assert client.get('/api/secret-inbox/status/'+mid, base_url='https://enriqwe.es').json['status'] == 'queued'
                with contextlib.redirect_stdout(logs), contextlib.redirect_stderr(logs):
                    assert run(worker, once=True, message_id=mid) == 0
                expect(page.locator('#status')).to_have_class(re.compile(r'\bok\b'), timeout=15000)
                remote = client.get('/api/secret-inbox/status/'+mid, base_url='https://enriqwe.es').json
                assert remote['status'] == 'stored' and remote['stored_at']
                receipt = inbox.receipt(mid)
                assert receipt is not None and receipt['status'] == 'stored'
                assert requests == [mid]
                assert password.encode() not in (home/'vault'/'vault.json.enc').read_bytes()
                assert password.encode() not in (home/'browser-login-inbox'/'receipts'/(mid+'.dpapi')).read_bytes()
                page.goto('https://enriqwe.es/login')
                port, endpoint = (Path(tmp)/'chromium'/'DevToolsActivePort').read_text().splitlines()[:2]
                supervisor = SUPERVISOR_REGISTRY.get_or_start(task, 'ws://127.0.0.1:'+port+endpoint)
                public_raw = bvt._handle_vault({'action':'fill', 'handle':receipt['handle']}, task_id=task)
                public_fill = json.loads(public_raw)
                assert public_fill['success'] and public_fill['filled_fields'] == 2 and public_fill['identifier_filled'], public_fill
                assert password not in public_raw
                raw = bvt.browser_vault_fill(receipt['handle'], task_id=task, with_identifier=True)
                filled = json.loads(raw)
                assert filled['success'] and filled['filled_fields'] == 2, filled
                assert password not in raw
                # Explicit boolean only: no secret DOM value leaves the page.
                assert page.locator('input[name=password]').evaluate('(e) => e.value.length > 0')
                page.locator('button').click()
                page.wait_for_url('https://enriqwe.es/success')
                assert signed_in == [True]
                page.goto('https://wrong.example.invalid/login')
                refused = json.loads(bvt.browser_vault_fill(receipt['handle'], task_id=task))
                assert refused['error_type'] == 'origin_mismatch', refused
                assert page.locator('input[name=password]').evaluate('(e) => e.value.length === 0')
                assert password not in logs.getvalue()
                assert password not in json.dumps(remote) + json.dumps(receipt)
                assert password not in redact_registered_vault_values(password)
                print(json.dumps({'synthetic_only':True, 'production_network_requests':0,
                    'browser':'Edge Chromium', 'id':mid, 'remote_status':remote['status'],
                    'stored_at_present':bool(remote['stored_at']), 'local_receipt':receipt,
                    'public_browser_vault_fill':public_fill,
                    'exact_id_pull':True, 'encrypted_at_rest':True, 'autofill':filled,
                    'synthetic_login_authenticated':True, 'wrong_origin_refused':True,
                    'logs_secret_free':True, 'redaction_verified':True}, sort_keys=True))
            finally:
                SUPERVISOR_REGISTRY.stop(task)
                context.close()


if __name__ == '__main__':
    main()
