"""Opt-in Windows smoke: SAPI in memory -> isolated Flask -> real offline CPU STT."""

import io
import os
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

from test_audio import CLAIM, EXPORT, FINISH, local_portal, upload

pytest_plugins = ["test_audio"]


@pytest.mark.parametrize(
    ("version", "accepted"),
    [("18.1.0", False), ("18.1.1", True), ("19.0.0", True)],
)
def test_audio_modules_requires_pyav_without_double_free(monkeypatch, version, accepted):
    import voice_worker as worker

    fake_av = SimpleNamespace(__version__=version)
    fake_numpy = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "av", fake_av)
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy)

    if not accepted:
        with pytest.raises(RuntimeError, match="PyAV 18.1.1 or later is required"):
            worker.audio_modules()
        return

    assert worker.audio_modules() == (fake_av, fake_numpy)


def test_model_readiness_is_checked_before_claim(client, app, worker, monkeypatch):
    import family_notes as journal
    import voice_worker as w

    upload(client)
    calls = []

    def exchange(token, action, payload=None):
        calls.append(action)
        bot = app.test_client()
        if action == "claim":
            job = bot.post(CLAIM, headers=worker)
            return job.headers["X-Lease"], job.data
        response = bot.post(FINISH, headers=worker, json=payload)
        assert response.status_code == 204

    def unavailable():
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(w, "post", exchange)
    monkeypatch.setattr(w, "audio_modules", lambda: None, raising=False)
    monkeypatch.setattr(w, "model", unavailable)
    with pytest.raises(RuntimeError, match="model unavailable"):
        w.consume(worker["Authorization"][7:])

    assert calls == []
    with journal.database() as db:
        row = db.execute("SELECT status,attempts FROM voice").fetchone()
    assert tuple(row) == ("pending", 0)


def test_decoder_readiness_is_checked_before_claim(client, app, worker, monkeypatch):
    import family_notes as journal
    import voice_worker as w

    upload(client)
    calls = []

    def exchange(token, action, payload=None):
        calls.append(action)
        bot = app.test_client()
        if action == "claim":
            job = bot.post(CLAIM, headers=worker)
            return job.headers["X-Lease"], job.data
        response = bot.post(FINISH, headers=worker, json=payload)
        assert response.status_code == 204

    def unavailable():
        raise RuntimeError("decoder unavailable")

    monkeypatch.setattr(w, "post", exchange)
    monkeypatch.setattr(w, "audio_modules", unavailable)
    monkeypatch.setattr(w, "model", lambda: None)
    with pytest.raises(RuntimeError, match="decoder unavailable"):
        w.consume(worker["Authorization"][7:])

    assert calls == []
    with journal.database() as db:
        row = db.execute("SELECT status,attempts FROM voice").fetchone()
    assert tuple(row) == ("pending", 0)


@pytest.mark.skipif(
    os.getenv("VOICE_SMOKE") != "1",
    reason="needs cached Whisper small and Spanish SAPI",
)
def test_offline(client, app, worker, monkeypatch, capsys):
    import voice_worker as w

    script = """
    Add-Type -AssemblyName System.Speech
    $s=New-Object System.Speech.Synthesis.SpeechSynthesizer
    $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,[System.Speech.Synthesis.VoiceAge]::NotSet,0,[cultureinfo]'es-ES')
    $m=New-Object System.IO.MemoryStream
    $s.SetOutputToWaveStream($m)
    $s.Speak('Buenos días. Esta es una prueba de voz para el diario.')
    $s.SetOutputToNull()
    $b=$m.ToArray()
    [Console]::OpenStandardOutput().Write($b,0,$b.Length)
    """
    audio = subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
    )
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        page = browser.new_page(viewport={"width": 390, "height": 780}, is_mobile=True)
        page.set_default_timeout(5000)
        page.route("**/*", local_portal(client))
        page.goto("http://localhost/family-notes")
        page.locator("fieldset label").last.click()
        page.locator("input[type=file]").set_input_files(
            {"name": "voz.wav", "mimeType": "audio/wav", "buffer": audio}
        )
        page.get_by_role("button", name="Guardar entrada").click()
        page.get_by_text("Pendiente", exact=True).wait_for()
        browser.close()
    calls, network = [], []

    def deny(*args):
        network.append(True)
        raise RuntimeError("network denied")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    monkeypatch.setenv("JOURNAL_WORKER_TOKEN", worker["Authorization"][7:])

    class Local:
        def __init__(self, host, timeout):
            assert host == "enriqwe.es"

        def request(self, method, path, body, headers):
            calls.append(path)
            self.response = app.test_client().open(
                path, method=method, data=body, headers=headers
            )

        def getresponse(self):
            r = self.response
            return SimpleNamespace(
                status=r.status_code,
                read=io.BytesIO(r.data).read,
                getheader=r.headers.get,
            )

        def close(self):
            pass

    monkeypatch.setattr(w.http.client, "HTTPSConnection", Local)
    audio_path = client.get(EXPORT).json[0]["audio"]
    w.main(once=True)
    (row,) = client.get(EXPORT).json
    assert row["status"] == "done" and "prueba" in row["body"].lower()
    assert "audio" not in row and client.get(audio_path).status_code == 404
    assert (
        row["author"] == "Gabi" and "prueba" in client.get("/family-notes").text.lower()
    )
    assert (
        upload(
            client, b"RIFF" + bytes(4) + b"WAVE" + bytes(80), key="b" * 32
        ).status_code
        == 201
    )
    w.main(once=True)
    assert client.get(EXPORT).json[-1]["status"] == "error"
    assert calls == [CLAIM, FINISH] * 2 and not network
    out, err = capsys.readouterr()
    assert not out and "prueba" not in err and "RIFF" not in err


@pytest.mark.skipif(os.getenv("VOICE_SMOKE") != "1", reason="needs PyAV")
def test_duration_and_cleanup(tmp_path, monkeypatch):
    import wave

    import voice_worker as w

    monkeypatch.chdir(tmp_path)
    audio = io.BytesIO()
    with wave.open(audio, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", ""))
        writer.writeframes(bytes(301 * 32000))
    with pytest.raises(w.InvalidAudio):
        w.decode(audio.getvalue())
    assert not list(tmp_path.iterdir())


def test_lost_receipt(client, worker, monkeypatch):
    import voice_worker as w

    upload(client)
    calls = []

    def post(token, action, payload=None):
        calls.append(action)
        if action == "claim":
            job = client.post(CLAIM, headers=worker)
            return job.headers["X-Lease"], job.data
        response = client.post(FINISH, headers=worker, json=payload)
        assert response.status_code == 204
        if len(calls) == 2:
            raise TimeoutError()

    monkeypatch.setattr(w, "post", post)
    monkeypatch.setattr(w, "audio_modules", lambda: None)
    monkeypatch.setattr(w, "decode", lambda data: None)
    monkeypatch.setattr(
        w,
        "model",
        lambda: SimpleNamespace(
            transcribe=lambda *a, **kw: ([SimpleNamespace(text="voz")], None)
        ),
    )
    monkeypatch.setattr(w.time, "sleep", lambda _: None)
    assert w.consume(worker["Authorization"][7:])
    assert calls == ["claim", "finish", "finish"]
    assert client.get(EXPORT).json[0]["body"] == "x\n\nvoz"


def test_transient_finish_response_is_retried_with_same_result(monkeypatch):
    import voice_worker as w

    lease = "a" * 64
    requests = []
    finishes = 0

    class Response:
        def __init__(self, status, body=b"", headers=None):
            self.status = status
            self.body = body
            self.headers = headers or {}

        def getheader(self, name, default=None):
            return self.headers.get(name, default)

        def read(self, size=-1):
            return self.body if size < 0 else self.body[:size]

    class Connection:
        def __init__(self, host, timeout):
            self.response = None

        def request(self, method, path, body, headers):
            nonlocal finishes
            requests.append((method, path, body, headers))
            if path.endswith("/claim"):
                self.response = Response(
                    200, b"synthetic-audio", {"X-Lease": lease}
                )
            else:
                finishes += 1
                self.response = Response(503 if finishes == 1 else 204)

        def getresponse(self):
            return self.response

        def close(self):
            pass

    monkeypatch.setattr(w.http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(w, "audio_modules", lambda: None)
    monkeypatch.setattr(w, "decode", lambda data: None)
    monkeypatch.setattr(
        w,
        "model",
        lambda: SimpleNamespace(
            transcribe=lambda *a, **kw: ([SimpleNamespace(text="voz")], None)
        ),
    )
    monkeypatch.setattr(w.time, "sleep", lambda _: None)

    assert w.consume("token")
    assert [request[1].rsplit("/", 1)[1] for request in requests] == [
        "claim",
        "finish",
        "finish",
    ]
    assert requests[1][2] == requests[2][2]
