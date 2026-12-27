"""Run only inside the disposable, networkless container described in README."""

import os
import stat
from pathlib import Path

if (
    not Path("/.dockerenv").exists()
    or os.getenv("DASHBOARD_AUTH_DIR") != "/tmp/isolated"
):
    raise SystemExit("Requires isolated container")

mounts = [line.split() for line in Path("/proc/self/mounts").read_text().splitlines()]
for root in ("/tmp", "/data"):
    if [
        row[2] for row in mounts if row[1] == root or row[1].startswith(root + "/")
    ] != ["tmpfs"]:
        raise SystemExit("Requires disposable tmpfs mounts without nested mounts")
expected = Path("/data/enriqwe-state/family-notes/family-notes.sqlite3")
expected.parent.mkdir(parents=True, mode=0o755)

import concurrent.futures as cf
import multiprocessing as mp
import secrets

import dashboard_server as d

import family_notes as journal

assert str(d.auth.db_path) == "/tmp/isolated/auth.sqlite3"
assert Path(journal.DATABASE) == expected and not expected.exists()
assert not d.auth.users()
owner = "owner@example.invalid"
member = "member@example.invalid"
other = "other@example.invalid"
for u in (owner, member, other):
    d.auth.create_or_update_user(u, secrets.token_urlsafe(), confirmed=True)
with d.auth.connect() as conn:
    conn.execute("UPDATE users SET role='admin' WHERE email=?", (owner,))
d.auth.set_permissions(member, ["palabrotas"])
url = "/family-notes"


def signed_in(user):
    c = d.app.test_client()
    assert c.get(url).status_code == 302
    with c.session_transaction() as s:
        s["user_email"] = user
    return c


admin = signed_in(owner)
c = signed_in(member)
for user, client in [(other, signed_in(other)), (owner, admin), (member, c)]:
    home = client.get("/")
    assert home.status_code == 200
    assert (url in home.text) == (user == owner)
    assert client.get(url).status_code == (200 if user == owner else 403)
catalog = admin.get("/permissions")
assert catalog.status_code == 200
assert 'name="access_key" value="family-notes"' in catalog.text


def assign(keys):
    assert (
        admin.post(
            "/permissions", data={"email": member, "access_key": keys}
        ).status_code
        == 302
    )
    assert d.auth.permissions_for(member) == set(keys)


assign(["palabrotas", "family-notes"])
assert url in c.get("/").text and c.get(url).status_code == 200
print("isolated portal + tiles + admin catalog + manual grant OK")


def write(i):
    c = d.app.test_client()
    with c.session_transaction() as s:
        s["user_email"] = member
    token = journal.csrf_token(d.app, member)
    r = c.post(
        url,
        json={
            "author": journal.AUTHORS[i % 2],
            "occurred_on": "2024-01-01",
            "body": str(i),
        },
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 201


def worker(start):
    with cf.ThreadPoolExecutor(4) as threads:
        list(threads.map(write, range(start, start + 40)))


with mp.get_context("fork").Pool(2) as pool:
    pool.map(worker, [0, 40])
rows = c.get(url + "/export.json").json
assert sorted(int(row["body"]) for row in rows) == list(range(80))
assert expected.is_file() and expected.stat().st_size > 0
assert stat.S_IMODE(expected.parent.stat().st_mode) == 0o700
assert stat.S_IMODE(expected.stat().st_mode) == 0o600


def queue_smoke():
    import hashlib
    import io
    import wave

    content = io.BytesIO()
    with wave.open(content, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(bytes(600000))
    raw = content.getvalue()
    headers = {"X-CSRF-Token": journal.csrf_token(d.app, member)}
    response = c.post(
        url + "/audio",
        data={
            "author": journal.AUTHORS[1],
            "occurred_on": "2024-01-01",
            "body": "",
            "key": secrets.token_hex(16),
            "audio": (io.BytesIO(raw), "x.wav", "audio/wav"),
        },
        headers=headers,
    )
    assert response.status_code == 201
    path = response.json["entries"][0]["audio"]
    assert c.get(path).data == raw
    token = secrets.token_hex(32)
    os.environ["JOURNAL_WORKER_SHA256"] = hashlib.sha256(token.encode()).hexdigest()
    auth = {"Authorization": "Bearer " + token}

    def claim(_):
        return d.app.test_client().post(url + "/audio/claim", headers=auth)

    with cf.ThreadPoolExecutor(4) as threads:
        jobs = list(threads.map(claim, range(4)))
    assert sorted(j.status_code for j in jobs) == [200, 204, 204, 204]
    job = next(j for j in jobs if j.status_code == 200)
    assert job.data == raw
    assert (
        d.app.test_client()
        .post(
            url + "/audio/finish",
            headers=auth,
            json={"lease": job.headers["X-Lease"], "text": "prueba"},
        )
        .status_code
        == 204
    )
    entry = c.get(url + "/export.json").json[-1]
    assert entry["body"] == "prueba" and "audio" not in entry
    assert c.get(path).status_code == 404
    return path


attachment = queue_smoke()
assign(["palabrotas"])
assert c.get(attachment).status_code == 403
print("attachment + exclusive claim + result + revocation OK")
assert c.get(url).status_code == 403 and c.get(url + "/export.json").status_code == 403
print("fixed tmpfs path + 2x4 writes + export 80/80 + revocation OK")
