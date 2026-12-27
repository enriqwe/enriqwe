"""Outbound-only journal consumer. Never print HTTP bodies, tokens or decoder exceptions."""

import http.client
import io
import json
import os
import re
import sys
import time
from functools import lru_cache

MAX_BYTES = 12 * 1024**2


def post(token, action, payload=None):
    conn = http.client.HTTPSConnection("enriqwe.es", timeout=60)
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    body = json.dumps(payload, ensure_ascii=False).encode() if payload else b""
    try:
        conn.request("POST", "/family-notes/audio/" + action, body, headers)
        res = conn.getresponse()
        if 500 <= res.status < 600:
            raise http.client.HTTPException("Transient server response")
        if res.status == 204:
            return None
        if action != "claim" or res.status != 200:
            raise RuntimeError("Unexpected response")
        lease = res.getheader("X-Lease", "")
        audio = res.read(MAX_BYTES + 1)
        if not re.fullmatch("[0-9a-f]{64}", lease) or len(audio) > MAX_BYTES:
            raise RuntimeError("Invalid envelope")
        return lease, audio
    finally:
        conn.close()


@lru_cache(maxsize=1)
def model():
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    from faster_whisper import WhisperModel

    return WhisperModel(
        "small", device="cpu", compute_type="int8", local_files_only=True, cpu_threads=4
    )


class InvalidAudio(Exception):
    pass


def audio_modules():
    import av
    import numpy as np

    try:
        av_version = tuple(int(part) for part in av.__version__.split("."))
    except (AttributeError, TypeError, ValueError):
        raise RuntimeError("PyAV 18.1.1 or later is required") from None
    if av_version[:3] < (18, 1, 1):
        raise RuntimeError("PyAV 18.1.1 or later is required")
    return av, np


def decode(data):
    av, np = audio_modules()

    av.logging.set_level(av.logging.PANIC)
    # Never allow playlists, nested URLs, or external media references.
    if data.startswith(b"RIFF"):
        fmt = "wav"
    elif data[4:8] == b"ftyp":
        fmt = "mov"
    elif data.startswith(bytes.fromhex("1a45dfa3")):
        fmt = "matroska"
    elif data.startswith(b"OggS"):
        fmt = "ogg"
    else:
        fmt = "mp3"
    samples = bytearray()
    try:
        with av.open(
            io.BytesIO(data), format=fmt, options={"protocol_whitelist": "none"}
        ) as media:
            if media.streams.video or len(media.streams.audio) != 1:
                raise InvalidAudio()
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in media.decode(audio=0):
                frame.pts = None
                for mono in resampler.resample(frame):
                    samples.extend(mono.to_ndarray().tobytes())
                if len(samples) > 16000 * 2 * 300:
                    raise InvalidAudio()
            for mono in resampler.resample(None):
                samples.extend(mono.to_ndarray().tobytes())
    except (av.error.FFmpegError, ValueError, EOFError) as exc:
        raise InvalidAudio() from exc
    if not samples or len(samples) > 16000 * 2 * 300:
        raise InvalidAudio()
    return np.frombuffer(samples, dtype="int16").astype("float32") / 32768


def consume(token):
    audio_modules()
    transcriber = model()
    job = post(token, "claim")
    if not job:
        return False
    lease, audio = job
    try:
        samples = decode(audio)
        segments, _ = transcriber.transcribe(
            samples, language="es", task="transcribe", vad_filter=True
        )
        text = "".join(s.text for s in segments).strip()
        if not text or len(text) > 40000:
            raise InvalidAudio()
        result = {"text": text}
    except InvalidAudio:
        result = {"error": "invalid"}
    except Exception:  # noqa: BLE001 - decoder/model diagnostics must not leak user content
        result = {"error": "retry"}
    for attempt in range(3):
        try:
            post(token, "finish", dict(result, lease=lease))
            return True
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise
            time.sleep(2**attempt)


def main(once=False):
    token = os.environ.get("JOURNAL_WORKER_TOKEN", "")
    if not re.fullmatch("[0-9a-f]{64}", token):
        raise SystemExit("Falta la credencial del transcriptor.")
    while True:
        try:
            worked = consume(token)
        except (RuntimeError, OSError, http.client.HTTPException):
            if once:
                raise SystemExit("No se pudo consultar o confirmar la tarea.") from None
            print("Transcriptor sin conexión o sin autorización.", file=sys.stderr)
            worked = False
        if once:
            return
        if not worked:
            time.sleep(120)


if __name__ == "__main__":
    main(once="--once" in sys.argv)
