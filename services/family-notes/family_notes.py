import hmac
import os
import re
import secrets
import shutil
import sqlite3
import time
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
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("""CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY, author TEXT NOT NULL, occurred_on TEXT NOT NULL,
            body TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS voice (
            note INTEGER PRIMARY KEY REFERENCES notes(id), request_id TEXT UNIQUE NOT NULL,
            fingerprint TEXT NOT NULL, ext TEXT NOT NULL, audio BLOB NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
            lease TEXT, expires INTEGER NOT NULL DEFAULT 0, receipt TEXT)""")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS note_id_sequence (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                last_id INTEGER NOT NULL)"""
        )
        yield conn


def latest(conn, export=False):
    order = "ASC" if export else "DESC LIMIT 20"
    rows = conn.execute(
        """SELECT author, occurred_on, body, created_at, note, status,
                  length(voice.audio) AS audio_size
        FROM notes LEFT JOIN voice ON notes.id=voice.note ORDER BY notes.id """
        + order
    )
    result = []
    for row in rows:
        item = dict(row)
        note = item.pop("note")
        audio_size = item.pop("audio_size", 0)
        if note is None:
            item.pop("status")
        elif audio_size:
            item["audio"] = f"/family-notes/audio/{note}"
        result.append(item)
    return result


MAX_SQLITE_INTEGER = (1 << 63) - 1
MAX_AUDIO = 12 * 1024**2
QUOTA = 128 * 1024**2


def next_note_id(conn):
    maximum = conn.execute(
        """SELECT max(note_id) FROM (
               SELECT id AS note_id FROM notes
               UNION ALL SELECT note AS note_id FROM voice
           )"""
    ).fetchone()[0] or 0
    conn.execute(
        "INSERT OR IGNORE INTO note_id_sequence(singleton,last_id) VALUES (1,?)",
        (maximum,),
    )
    last_id = conn.execute(
        "SELECT last_id FROM note_id_sequence WHERE singleton=1"
    ).fetchone()[0]
    note_id = max(last_id, maximum) + 1
    if note_id > MAX_SQLITE_INTEGER:
        abort(make_response("", 507))
    conn.execute(
        "UPDATE note_id_sequence SET last_id=? WHERE singleton=1", (note_id,)
    )
    return note_id


def audio_type(data, mime):
    if len(data) < 32:
        abort(415)
    if (
        mime in ("audio/wav", "audio/x-wav")
        and data[:4] == b"RIFF"
        and data[8:12] == b"WAVE"
    ):
        return "wav"
    if (
        mime in ("audio/webm", "video/webm")
        and data.startswith(bytes.fromhex("1a45dfa3"))
        and b"webm" in data[:128]
    ):
        return "webm"
    if mime in ("audio/mp4", "audio/x-m4a", "audio/m4a") and data[4:8] == b"ftyp":
        return "m4a"
    if mime == "audio/ogg" and data.startswith(b"OggS"):
        return "ogg"
    if mime == "audio/mpeg" and (
        data.startswith(b"ID3") or (data[0] == 255 and data[1] & 224 == 224)
    ):
        return "mp3"
    abort(415)


def enqueue(conn, account, fields):
    key = request.form.get("key", "")
    if (
        not re.fullmatch("[0-9a-f]{32}", key)
        or len(request.files.getlist("audio")) != 1
    ):
        abort(400)
    file = request.files["audio"]
    data = file.read(MAX_AUDIO + 1)
    if len(data) > MAX_AUDIO:
        abort(413)
    ext = audio_type(data, file.mimetype)
    ident = sha256((account + ":" + key).encode()).hexdigest()
    fingerprint = sha256(repr((*fields, ext)).encode() + data).hexdigest()
    conn.execute("BEGIN IMMEDIATE")
    existing = conn.execute(
        "SELECT fingerprint,note FROM voice WHERE request_id=?", (ident,)
    ).fetchone()
    if existing:
        if existing["fingerprint"] != fingerprint:
            abort(409)
        if not conn.execute(
            "SELECT 1 FROM notes WHERE id=?", (existing["note"],)
        ).fetchone():
            abort(409)
        return
    used = conn.execute("SELECT coalesce(sum(length(audio)),0) FROM voice").fetchone()[
        0
    ]
    free = shutil.disk_usage(Path(DATABASE).parent).free
    if used + len(data) > QUOTA or free < 64 * 1024**2 + 2 * len(data):
        abort(make_response("", 507))
    note = next_note_id(conn)
    conn.execute(
        """INSERT INTO notes(id,author,occurred_on,body,created_at)
           VALUES (?,?,?,?,?)""",
        (note, *fields, datetime.now(UTC).isoformat()),
    )
    conn.execute(
        "INSERT INTO voice(note,request_id,fingerprint,ext,audio) VALUES (?,?,?,?,?)",
        (note, ident, fingerprint, ext, data),
    )


def entry_fields(audio=False):
    data = dict(request.form) if audio else request.get_json(silent=True)
    if not isinstance(data, dict) or data.get("author") not in AUTHORS:
        abort(400)
    body, day = data.get("body"), data.get("occurred_on")
    if not isinstance(body, str) or (not audio and not body.strip()):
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
                conn.execute("BEGIN IMMEDIATE")
                note_id = next_note_id(conn)
                conn.execute(
                    """INSERT INTO notes(id,author,occurred_on,body,created_at)
                       VALUES (?,?,?,?,?)""",
                    (note_id, *fields, datetime.now(UTC).isoformat()),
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
            response = jsonify(latest(conn, export=True))
        response.headers["Content-Disposition"] = 'attachment; filename="diario.json"'
        response.cache_control.no_store = True
        return response

    @app.route("/family-notes/audio", methods=["POST", "OPTIONS"])
    @auth.require_login
    def upload_audio():
        require_access("family-notes")
        if request.method == "OPTIONS":
            return "", 204
        account = auth.clean_email(session.get("user_email"))
        token = request.headers.get("X-CSRF-Token", "")
        if not token.isascii() or not hmac.compare_digest(
            token, csrf_token(app, account)
        ):
            abort(403)
        request.max_content_length = MAX_AUDIO + 65536
        request.max_form_parts = 5
        fields = entry_fields(audio=True)
        with database() as conn:
            enqueue(conn, account, fields)
            result = jsonify(saved=True, entries=latest(conn))
        result.cache_control.no_store = True
        return result, 201

    @app.route("/family-notes/audio/<int:note>", methods=["GET", "OPTIONS"])
    @auth.require_login
    def download_audio(note):
        require_access("family-notes")
        if request.method == "OPTIONS":
            return "", 204
        if note > MAX_SQLITE_INTEGER:
            abort(404)
        with database() as conn:
            row = conn.execute(
                "SELECT audio,ext FROM voice WHERE note=?", (note,)
            ).fetchone()
        if not row or not row[0]:
            abort(404)
        result = make_response(row[0])
        result.content_type = "application/octet-stream"
        result.headers["Content-Disposition"] = (
            f'attachment; filename="diario-{note}.{row[1]}"'
        )
        result.headers["X-Content-Type-Options"] = "nosniff"
        result.cache_control.no_store = True
        return result

    @app.post("/family-notes/audio/claim", provide_automatic_options=False)
    def voice_claim():
        require_worker()
        with database() as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            conn.execute(
                """UPDATE voice SET status='error',lease=NULL WHERE status='processing'
                         AND attempts>=3 AND expires<=?""",
                (now,),
            )
            job = conn.execute(
                """SELECT note,audio FROM voice WHERE status IN ('pending','processing')
                                AND expires<=? AND attempts<3 ORDER BY note LIMIT 1""",
                (now,),
            ).fetchone()
            if not job:
                return "", 204
            lease = secrets.token_hex(32)
            conn.execute(
                """UPDATE voice SET status='processing',attempts=attempts+1,
                         lease=?,expires=?,receipt=NULL WHERE note=?""",
                (lease, now + 900, job[0]),
            )
            result = make_response(job[1])
            result.content_type = "application/octet-stream"
            result.headers["X-Lease"] = lease
            result.cache_control.no_store = True
            return result

    @app.post("/family-notes/audio/finish", provide_automatic_options=False)
    def voice_finish():
        require_worker()
        request.max_content_length = 256 * 1024
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("lease"), str):
            abort(400)
        if not re.fullmatch("[0-9a-f]{64}", data["lease"]):
            abort(400)
        text = data.get("text")
        if set(data) == {"lease", "text"}:
            if not isinstance(text, str) or not text.strip() or len(text) > 40000:
                abort(400)
            try:
                text.encode()
            except UnicodeError:
                abort(400)
        elif set(data) != {"lease", "error"} or data["error"] not in (
            "invalid",
            "retry",
        ):
            abort(400)
        digest = sha256(request.get_data()).hexdigest()
        with database() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT note,status,expires,attempts,receipt FROM voice WHERE lease=?",
                (data["lease"],),
            ).fetchone()
            now = int(time.time())
            if row and row["receipt"] == digest:
                return "", 204
            if not row or row["status"] != "processing" or row["expires"] <= now:
                abort(409)
            status = "error"
            if text:
                status = "done"
                updated = conn.execute(
                    """UPDATE notes SET body=CASE WHEN body='' THEN ? ELSE body||? END
                                WHERE id=?""",
                    (text, "\n\n" + text, row["note"]),
                ).rowcount
                if updated != 1:
                    abort(409)
            elif data["error"] == "retry" and row["attempts"] < 3:
                status = "pending"
            conn.execute(
                """UPDATE voice SET status=?,expires=?,receipt=?,
                          audio=CASE WHEN ?='done' THEN X'' ELSE audio END WHERE note=?""",
                (status, now + 60, digest, status, row["note"]),
            )
        return "", 204


def require_worker():
    expected = os.environ.get("JOURNAL_WORKER_SHA256", "")
    header = request.headers.get("Authorization", "")
    if not re.fullmatch("Bearer [0-9a-f]{64}", header) or not re.fullmatch(
        "[0-9a-f]{64}", expected
    ):
        abort(403)
    if not hmac.compare_digest(sha256(header[7:].encode()).hexdigest(), expected):
        abort(403)
