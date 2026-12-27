import hashlib
import io
import secrets
import sqlite3
import wave

import pytest

from test_notes import EXPORT, URL, VALID, csrf_from, portal

pytest_plugins = ["test_notes"]

AUDIO = URL + "/audio"
CLAIM = AUDIO + "/claim"
FINISH = AUDIO + "/finish"


def wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(bytes(32000))
    return out.getvalue()


def upload(c, data=None, mime="audio/wav", key="a" * 32, csrf=None, **changes):
    if csrf is None:
        csrf = csrf_from(c.get(URL))
    fields = dict(VALID, **changes)
    fields.update(
        audio=(io.BytesIO(wav() if data is None else data), "original", mime), key=key
    )
    return c.post(AUDIO, data=fields, headers={"X-CSRF-Token": csrf})


def test_private_upload(tmp_path, monkeypatch):
    scope, auth, boot = portal(tmp_path, monkeypatch)
    boot()
    web = scope["app"]
    web.config.update(TESTING=True, SECRET_KEY=secrets.token_bytes(32))
    web.add_url_rule("/login", "login", lambda: "")
    c = web.test_client()
    assert upload(c, csrf="x").status_code == 302
    with c.session_transaction() as state:
        state["user_email"] = "member"
    assert upload(c, csrf="x").status_code == 403
    auth.set_permissions("member", ["family-notes"])
    assert upload(c, csrf="x").status_code == 403
    for data, mime, status in [
        (b"bad", "audio/wav", 415),
        (wav(), "text/plain", 415),
        (wav() + bytes(12 * 1024**2), "audio/wav", 413),
    ]:
        assert upload(c, data, mime).status_code == status
    assert c.get(EXPORT).json == []
    for _ in range(2):
        r = upload(c, author="Gabi", body="")
        assert r.status_code == 201 and r.cache_control.no_store
        assert r.json["entries"][0]["status"] == "pending"
    assert upload(c, body="different").status_code == 409
    (record,) = c.get(EXPORT).json
    path = record["audio"]
    assert record["author"] == "Gabi" and path.startswith(AUDIO + "/")
    res = c.get(path)
    assert res.data == wav() and res.cache_control.no_store
    assert res.headers["Content-Disposition"].startswith("attachment")
    auth.set_permissions("member", [])
    assert c.get(path).status_code == upload(c, csrf="x").status_code == 403
    with c.session_transaction() as state:
        state["user_email"] = "owner"
    assert c.get(path).data == wav()


def test_accepts_audio_only_webm_with_video_mime(client):
    webm = bytes.fromhex("1a45dfa3") + bytes(4) + b"webm" + bytes(24)
    response = upload(client, data=webm, mime="video/webm")
    assert response.status_code == 201


@pytest.fixture
def worker(monkeypatch):
    token = secrets.token_hex(32)
    monkeypatch.setenv(
        "JOURNAL_WORKER_SHA256", hashlib.sha256(token.encode()).hexdigest()
    )
    return {"Authorization": "Bearer " + token}


def expire():
    import family_notes as journal

    with journal.database() as db:
        db.execute("UPDATE voice SET expires=0")


def test_lease(client, app, worker, monkeypatch):
    import family_notes as journal

    upload(client)
    audio_path = client.get(EXPORT).json[0]["audio"]
    bot = app.test_client()
    assert client.post(CLAIM).status_code == 403
    assert bot.post(CLAIM, headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert bot.get(EXPORT, headers=worker).status_code == 302

    def claim():
        return bot.post(CLAIM, headers=worker)

    job = claim()
    assert job.data == wav() and job.cache_control.no_store
    assert claim().status_code == 204
    params = {"lease": job.headers["X-Lease"], "text": "hola"}

    def finish():
        return bot.post(FINISH, headers=worker, json=params).status_code

    assert bot.post(FINISH, json=params).status_code == 403
    expire()
    assert finish() == 409
    retry = claim()
    assert retry.data == wav() and finish() == 409
    params["lease"] = retry.headers["X-Lease"]
    assert finish() == finish() == 204
    params["text"] = "different"
    assert finish() == 409
    (record,) = client.get(EXPORT).json
    assert record["status"] == "done" and record["body"] == "x\n\nhola"
    assert "audio" not in record
    assert client.get(audio_path).status_code == 404
    with journal.database() as db:
        assert db.execute("PRAGMA secure_delete").fetchone()[0] == 1
    assert claim().status_code == 204
    monkeypatch.setattr(journal, "QUOTA", len(wav()))
    assert upload(client, key="b" * 32).status_code == 201
    assert len(client.get(EXPORT).json) == 2
    monkeypatch.delenv("JOURNAL_WORKER_SHA256")
    assert claim().status_code == 403


def test_transcript_write_failure_keeps_audio(client, app, worker):
    import family_notes as journal

    upload(client)
    audio_path = client.get(EXPORT).json[0]["audio"]
    bot = app.test_client()
    job = bot.post(CLAIM, headers=worker)
    with journal.database() as db:
        db.execute(
            """CREATE TRIGGER reject_transcript BEFORE UPDATE OF body ON notes
               BEGIN SELECT RAISE(ABORT, 'transcript write blocked'); END"""
        )

    with pytest.raises(sqlite3.IntegrityError, match="transcript write blocked"):
        bot.post(
            FINISH,
            headers=worker,
            json={"lease": job.headers["X-Lease"], "text": "hola"},
        )

    (record,) = client.get(EXPORT).json
    assert record["body"] == "x" and record["status"] == "processing"
    assert record["audio"] == audio_path and client.get(audio_path).data == wav()
    with journal.database() as db:
        size = db.execute("SELECT length(audio) FROM voice").fetchone()[0]
    assert size == len(wav())


def test_orphaned_upload_replay_conflicts_and_retains_audio(client):
    import family_notes as journal

    assert upload(client).status_code == 201
    audio_path = client.get(EXPORT).json[0]["audio"]
    with journal.database() as db:
        db.execute(
            "DELETE FROM notes WHERE id=(SELECT note FROM voice LIMIT 1)"
        )

    replayed = upload(client)
    assert replayed.status_code == 409
    with journal.database() as db:
        voice = db.execute("SELECT status,length(audio) AS size FROM voice").fetchone()
    assert voice["status"] == "pending" and voice["size"] == len(wav())
    assert client.get(audio_path).data == wav()


def test_orphaned_voice_row_keeps_audio_until_note_update_succeeds(client, app, worker):
    import family_notes as journal

    upload(client)
    audio_path = client.get(EXPORT).json[0]["audio"]
    bot = app.test_client()
    job = bot.post(CLAIM, headers=worker)
    with journal.database() as db:
        db.execute(
            "DELETE FROM notes WHERE id=(SELECT note FROM voice WHERE lease=?)",
            (job.headers["X-Lease"],),
        )

    response = bot.post(
        FINISH,
        headers=worker,
        json={"lease": job.headers["X-Lease"], "text": "hola"},
    )
    assert response.status_code == 409
    with journal.database() as db:
        row = db.execute("SELECT status,length(audio) AS size FROM voice").fetchone()
    assert row["status"] == "processing" and row["size"] == len(wav())
    assert client.get(audio_path).data == wav()


def test_orphaned_voice_lease_cannot_target_reused_note_id(client, app, worker):
    import family_notes as journal

    upload(client)
    bot = app.test_client()
    job = bot.post(CLAIM, headers=worker)
    with journal.database() as db:
        note_id = db.execute(
            "SELECT note FROM voice WHERE lease=?", (job.headers["X-Lease"],)
        ).fetchone()[0]
        db.execute("DELETE FROM notes WHERE id=?", (note_id,))

    saved = client.post(
        URL,
        json=dict(VALID, body="nuevo"),
        headers={"X-CSRF-Token": csrf_from(client.get(URL))},
    )
    assert saved.status_code == 201
    with journal.database() as db:
        new_note_id = db.execute("SELECT id FROM notes").fetchone()[0]

    finished = bot.post(
        FINISH,
        headers=worker,
        json={"lease": job.headers["X-Lease"], "text": "transcripcion antigua"},
    )
    assert finished.status_code == 409
    assert new_note_id != note_id
    (note,) = client.get(EXPORT).json
    assert note["body"] == "nuevo"
    with journal.database() as db:
        voice = db.execute("SELECT status,length(audio) AS size FROM voice").fetchone()
    assert voice["status"] == "processing" and voice["size"] == len(wav())


def test_audio_id_above_sqlite_integer_range_returns_404(client):
    upload(client)
    response = client.get(f"{AUDIO}/{2**63}")
    assert response.status_code == 404


def test_retry_limit(client, worker):
    upload(client)
    for i in range(3):
        job = client.post(CLAIM, headers=worker)
        assert job.status_code == 200
        if i == 0:
            params = {"lease": job.headers["X-Lease"], "error": "retry"}
            assert client.post(FINISH, headers=worker, json=params).status_code == 204
            assert client.post(CLAIM, headers=worker).status_code == 204
        expire()
    assert client.post(CLAIM, headers=worker).status_code == 204
    (row,) = client.get(EXPORT).json
    assert row["status"] == "error" and row["body"] == "x"
    assert client.get(row["audio"]).data == wav()


def local_portal(client):
    def serve(route):
        req = route.request
        assert req.url.startswith("http://localhost/family-notes")
        res = client.open(
            req.url.removeprefix("http://localhost"),
            method=req.method,
            data=req.post_data_buffer,
            content_type=req.headers.get("content-type"),
            headers={"X-CSRF-Token": req.headers.get("x-csrf-token", "")},
        )
        route.fulfill(
            status=res.status_code, content_type=res.content_type, body=res.data
        )

    return serve


def test_voice_ui_conflict_message(client):
    import os

    from playwright.sync_api import sync_playwright

    serve = local_portal(client)

    def conflict(route):
        if route.request.url.endswith(AUDIO) and route.request.method == "POST":
            route.fulfill(status=409, content_type="text/plain", body="")
        else:
            serve(route)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        page = browser.new_page(
            viewport={"width": 360, "height": 780}, is_mobile=True
        )
        page.set_default_timeout(4000)
        page.route("**/*", conflict)
        page.goto("http://localhost" + URL)
        page.locator("fieldset label").last.click()
        page.locator("input[type=file]").set_input_files(
            {"name": "voz.wav", "mimeType": "audio/wav", "buffer": wav()}
        )
        page.get_by_role("button", name="Guardar entrada").click()
        page.get_by_text(
            "No se pudo confirmar este audio. Revisa el diario antes de volver a intentarlo.",
            exact=True,
        ).wait_for()
        browser.close()


@pytest.mark.parametrize("width", [360, 1280])
def test_voice_ui(client, width, worker):
    import os

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.getenv("CHROMIUM"),
            args=["--use-fake-device-for-media-stream"],
        )
        page = browser.new_page(
            viewport={"width": width, "height": 780},
            permissions=["microphone"],
            is_mobile=width < 500,
        )
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", local_portal(client))
        page.goto("http://localhost" + URL)
        page.locator("fieldset label").last.click()
        assert page.locator("input[type=file]").count() == 1
        page.locator("input[type=file]").set_input_files(
            {"name": "voz.wav", "mimeType": "audio/wav", "buffer": wav()}
        )
        save = page.get_by_role("button", name="Guardar entrada")
        save.click()
        page.get_by_text("Pendiente", exact=True).wait_for()
        job = client.post(CLAIM, headers=worker)
        assert job.data == wav()
        assert (
            client.post(
                FINISH,
                headers=worker,
                json={"lease": job.headers["X-Lease"], "text": "<b>voz</b>"},
            ).status_code
            == 204
        )
        page.reload()
        assert page.locator("article p").text_content() == "<b>voz</b>"
        assert page.locator("article b").count() == 0
        page.get_by_text("Transcrito; audio eliminado", exact=True).wait_for()
        assert page.get_by_text("Descargar audio", exact=True).count() == 0
        page.locator("fieldset label").last.click()
        page.locator("textarea").fill("Nota de seguimiento")
        page.get_by_role("button", name="Guardar entrada").click()
        page.get_by_text("Nota de seguimiento", exact=True).wait_for()
        assert page.get_by_text("Transcrito; audio eliminado", exact=True).count() == 1
        page.locator("fieldset label").last.click()
        page.evaluate(
            "() => { navigator.mediaDevices.getUserMedia = async () => { throw new Error('denied'); }; }"
        )
        start = page.get_by_role("button", name="Grabar audio")
        start.click()
        page.get_by_text("Revisa los permisos", exact=False).wait_for()
        page.evaluate("""() => {
          navigator.mediaDevices.getUserMedia = async () => {
            const ctx = new AudioContext();
            const oscillator = ctx.createOscillator();
            const target = ctx.createMediaStreamDestination();
            oscillator.connect(target); oscillator.start();
            await ctx.resume();
            return target.stream;
          };
        }""")
        start.click()
        stop = page.get_by_role("button", name="Parar")
        stop.wait_for()
        assert save.is_disabled()
        page.wait_for_timeout(650)
        stop.click()
        page.get_by_text("Audio listo", exact=False).wait_for()
        save.click()
        page.get_by_text("Pendiente", exact=True).wait_for()
        assert len(client.get(EXPORT).json) == 3
        assert (
            page.evaluate("document.documentElement.scrollWidth") == width
            and not errors
        )
        browser.close()
