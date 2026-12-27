import hmac
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import abort, jsonify, make_response, render_template, request, session

AUTHORS = ("Enrique", "Gabi")

DATABASE = "/data/enriqwe-state/family-notes/family-notes.sqlite3"


def csrf_token(app, account):
    secret = app.secret_key
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    if not isinstance(secret, bytes) or not secret:
        abort(500)
    return hmac.new(
        secret, b"family-notes\0" + account.encode("utf-8"), sha256
    ).hexdigest()


@contextmanager
def database():
    path = Path(DATABASE)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.parent.chmod(0o700)
    with closing(sqlite3.connect(path, timeout=15)) as conn, conn:
        path.chmod(0o600)
        conn.row_factory = sqlite3.Row
        conn.execute("""CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY, author TEXT NOT NULL, occurred_on TEXT NOT NULL,
            body TEXT NOT NULL, created_at TEXT NOT NULL)""")
        yield conn


def latest(conn):
    rows = conn.execute(
        "SELECT author, occurred_on, body, created_at FROM notes ORDER BY id DESC LIMIT 20"
    )
    return [dict(row) for row in rows]


def entry_fields():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.get("author") not in AUTHORS:
        abort(400)
    body, day = data.get("body"), data.get("occurred_on")
    if not isinstance(body, str) or not body.strip():
        abort(400)
    try:
        body.encode("utf-8")
        if date.fromisoformat(day).isoformat() != day:
            abort(400)
    except (ValueError, TypeError):
        abort(400)
    return data["author"], day, body


def register(app, auth, require_access):
    @app.route("/family-notes", methods=["GET", "POST", "OPTIONS"], endpoint="journal")
    @auth.require_login
    def journal():
        require_access("family-notes")
        if request.method == "OPTIONS":
            return "", 204
        if request.method == "POST":
            expected = csrf_token(app, auth.clean_email(session.get("user_email")))
            token = request.headers.get("X-CSRF-Token", "")
            if not token.isascii() or not hmac.compare_digest(token, expected):
                abort(403)
            fields = entry_fields()
            with database() as conn:
                conn.execute(
                    "INSERT INTO notes(author, occurred_on, body, created_at) VALUES (?,?,?,?)",
                    (*fields, datetime.now(UTC).isoformat()),
                )
                entries = latest(conn)
            response = jsonify(saved=True, entries=entries)
            response.cache_control.no_store = True
            return response, 201
        with database() as conn:
            entries = latest(conn)
        response = make_response(
            render_template(
                "family_notes.html",
                authors=AUTHORS,
                entries=entries,
                today=datetime.now(ZoneInfo("Europe/Madrid")).date().isoformat(),
                csrf=csrf_token(app, auth.clean_email(session.get("user_email"))),
            )
        )
        response.cache_control.no_store = True
        return response

    @app.route(
        "/family-notes/export.json",
        methods=["GET", "OPTIONS"],
        endpoint="journal_export",
    )
    @auth.require_login
    def export():
        require_access("family-notes")
        if request.method == "OPTIONS":
            return "", 204
        with database() as conn:
            rows = conn.execute(
                "SELECT author, occurred_on, body, created_at FROM notes ORDER BY id"
            )
            response = jsonify([dict(row) for row in rows])
        response.headers["Content-Disposition"] = 'attachment; filename="diario.json"'
        response.cache_control.no_store = True
        return response
