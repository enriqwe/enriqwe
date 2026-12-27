"""Opt-in Windows smoke: SAPI in memory -> isolated Flask -> real offline CPU STT."""

import io
import os
import socket
import subprocess
from types import SimpleNamespace

import pytest

from test_audio import CLAIM, EXPORT, FINISH, local_portal, upload

pytest_plugins = ["test_audio"]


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
    w.main(once=True)
    (row,) = client.get(EXPORT).json
    assert row["status"] == "done" and "prueba" in row["body"].lower()
    assert client.get(row["audio"]).data == audio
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
