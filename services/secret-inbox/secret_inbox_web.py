"""Encrypted-only website intake. SQLite commits queue and metadata receipts together.
Install only after auth initialization; never imports or initializes the dashboard.
"""
import base64
from contextlib import contextmanager, closing
from datetime import datetime, timedelta, timezone
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid
from flask import Blueprint, abort, jsonify, render_template, request, session

ID = re.compile('[0-9a-f]{32}', re.ASCII)


def install(app, require_admin, database, public_key, receiver_token):
    bp = Blueprint('secret_inbox', __name__, template_folder='templates', static_folder='inbox_static', static_url_path='/secret-inbox-assets')
    database = Path(database)

    @bp.before_request
    def activation_barrier():
        # Static assets remain available; every page/queue operation fails closed
        # before authentication callbacks, key/token lookup, parsing or SQLite.
        if request.endpoint != 'secret_inbox.static' and os.environ.get('SECRET_INBOX_ENABLED') != '1':
            return jsonify(error='unavailable'), 503

    @contextmanager
    def transaction():
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(database, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA secure_delete=ON')
            db.execute('PRAGMA synchronous=FULL')
            db.execute('CREATE TABLE IF NOT EXISTS inbox (id TEXT PRIMARY KEY, status TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, stored_at TEXT, chunks TEXT)')
            db.execute('BEGIN IMMEDIATE')
            # No global maintenance: retained rows/ciphertext require separate
            # operator authorization to remove. Enqueue fails closed at capacity.
            yield db

    def authorized():
        token = receiver_token()
        return isinstance(token, str) and len(token) >= 32 and hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer '+token)

    @bp.after_request
    def private(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Content-Security-Policy'] = "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @bp.get('/secrets')
    @bp.get('/secrets/')
    @require_admin
    def page():
        key = public_key()
        if not key: abort(503)
        csrf = session.setdefault('secret_inbox_csrf', uuid.uuid4().hex)
        return render_template('secret_inbox.html', csrf=csrf, public_key=key)

    @bp.post('/api/secret-inbox/messages')
    @require_admin
    def enqueue():
        csrf = session.get('secret_inbox_csrf')
        if not csrf or not hmac.compare_digest(request.headers.get('X-CSRF-Token',''), csrf): abort(403)
        if request.content_length is None or request.content_length > 100000: abort(413)
        body = request.get_json(silent=True)
        if type(body) is not dict or set(body) != {'chunks'}: abort(400)
        chunks = body['chunks']
        if type(chunks) is not list or not 1 <= len(chunks) <= 256: abort(400)
        try:
            for chunk in chunks:
                if not isinstance(chunk,str) or len(chunk)!=344: raise ValueError()
                raw = base64.b64decode(chunk,validate=True)
                if len(raw)!=256 or base64.b64encode(raw).decode()!=chunk: raise ValueError()
        except (ValueError,UnicodeError): abort(400)
        now = datetime.now(timezone.utc)
        mid = uuid.uuid4().hex
        created, expires = now.isoformat(), (now+timedelta(minutes=15)).isoformat()
        # Enqueue never processes a pre-existing ID.
        with transaction() as db:
            # Capacity bounds ALL retained rows, including expired and terminal
            # metadata/ciphertext. Never reclaim another ID to admit this one.
            if db.execute('SELECT count(*) FROM inbox').fetchone()[0] >= 200:
                abort(429)
            db.execute('INSERT INTO inbox VALUES (?,?,?,?,?,?)',(mid,'queued',created,expires,None,json.dumps(chunks)))
        return jsonify(id=mid,status='queued',created_at=created,expires_at=expires),202

    @bp.get('/api/secret-inbox/status/<mid>')
    @require_admin
    def status(mid):
        if not ID.fullmatch(mid): abort(404)
        with transaction() as db:
            row = db.execute('SELECT id,status,created_at,expires_at,stored_at FROM inbox WHERE id=?',(mid,)).fetchone()
        if row is None: abort(404)
        result = dict(row)
        if result['status'] == 'queued' and expired(result['expires_at']):
            result['status'] = 'expired'
        return jsonify(result)

    def expired(value):
        try:
            instant = datetime.fromisoformat(value)
            return instant.tzinfo is None or instant <= datetime.now(timezone.utc)
        except (ValueError, TypeError):
            return True

    @bp.get('/api/secret-inbox/pull')
    def pull():
        if not authorized(): abort(401)
        selected = request.args.getlist('id')
        if set(request.args) - {'id'} or (selected and (len(selected) != 1 or not ID.fullmatch(selected[0]))):
            abort(400)
        with transaction() as db:
            if selected:
                rows = db.execute("SELECT id,created_at,expires_at,chunks FROM inbox WHERE id=? AND status='queued' AND julianday(expires_at)>julianday(?)", (selected[0], datetime.now(timezone.utc).isoformat())).fetchall()
            else:
                rows = db.execute("SELECT id,created_at,expires_at,chunks FROM inbox WHERE status='queued' AND julianday(expires_at)>julianday(?) ORDER BY created_at LIMIT 10", (datetime.now(timezone.utc).isoformat(),)).fetchall()
        return jsonify(messages=[dict(id=r['id'],created_at=r['created_at'],expires_at=r['expires_at'],chunks=json.loads(r['chunks'])) for r in rows])

    @bp.post('/api/secret-inbox/ack/<mid>')
    def ack(mid):
        if not authorized(): abort(401)
        if not ID.fullmatch(mid): abort(404)
        with transaction() as db:
            row = db.execute('SELECT status,created_at,expires_at FROM inbox WHERE id=?',(mid,)).fetchone()
            if row is None: abort(404)
            if row['status'] == 'queued':
                # The authenticated receiver attests durable write/readback. Its
                # pre-write expiry check gates admission; ACK may arrive later.
                # Still reject corrupt lifetimes, rather than minting a receipt.
                try:
                    created = datetime.fromisoformat(row['created_at'])
                    expires = datetime.fromisoformat(row['expires_at'])
                    valid = (created.tzinfo is not None and expires.tzinfo is not None
                             and 0 < (expires-created).total_seconds() <= 900)
                except (ValueError, TypeError):
                    valid = False
                if not valid:
                    abort(409)
            if row['status'] not in {'queued', 'stored'}: abort(409)
            if row['status']=='queued':
                db.execute("UPDATE inbox SET status='stored',stored_at=?,chunks=NULL WHERE id=?",(datetime.now(timezone.utc).isoformat(),mid))
        return '',204

    @bp.post('/api/secret-inbox/terminal/<mid>/<outcome>')
    def terminal(mid, outcome):
        if not authorized(): abort(401)
        if not ID.fullmatch(mid) or outcome not in {'rejected', 'conflict'}: abort(404)
        # No body, names, parser errors or values accepted or returned. The status
        # and ciphertext deletion share a single durable SQLite transaction.
        with transaction() as db:
            row = db.execute('SELECT status,expires_at FROM inbox WHERE id=?', (mid,)).fetchone()
            if row is None: abort(404)
            if row['status'] == 'queued' and expired(row['expires_at']): abort(409)
            if row['status'] not in {'queued', outcome}: abort(409)
            if row['status'] == 'queued':
                db.execute('UPDATE inbox SET status=?,chunks=NULL WHERE id=?', (outcome, mid))
        return '', 204

    app.register_blueprint(bp)
