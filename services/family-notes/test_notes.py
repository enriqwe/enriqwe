"""Exercise the pinned portal's journal wiring and permission UI in isolation."""

import ast
import os
import re
from datetime import UTC
from hashlib import sha256
from pathlib import Path

import pytest
from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)

SOURCE = Path(os.environ["PORTAL_SOURCE"])
URL = "/family-notes"
KEY = "family-notes"


def portal(tmp_path, monkeypatch, state="existing"):
    import family_notes
    from overlay import transform, transform_auth

    monkeypatch.setenv("DASHBOARD_AUTH_DIR", str(tmp_path))
    monkeypatch.setattr(family_notes, "DATABASE", tmp_path / "test.sqlite3")
    auth_base = (SOURCE / "auth_core.py").read_bytes()
    raw = transform((SOURCE / "dashboard_server.py").read_bytes(), auth_base)
    auth_source = transform_auth(auth_base)
    scope = {"__name__": "isolated_auth"}
    # Both files are verified by transform before executing any pinned definitions.
    exec(compile(auth_source, "auth_core.py", "exec"), scope)  # noqa: S102
    scope.update(
        ADMIN_EMAILS=set(),
        ADMIN_EMAIL="owner",
        GABI_EMAIL="member",
        ICONS={"regulacion": ""},
        abort=abort,
        flash=flash,
        redirect=redirect,
        render_template_string=render_template_string,
        request=request,
        session=session,
        url_for=url_for,
        app=Flask(__name__),
    )
    auth = scope["AuthManager"](tmp_path, "test")
    scope["auth"] = auth
    auth.init_db()
    with auth.connect() as conn:
        conn.executemany(
            "INSERT INTO users(email, role, created_at) VALUES (?, ?, '0')",
            [("owner", "admin"), ("other", "user")],
        )
        if state not in {"missing", "deleted"}:
            conn.execute(
                "INSERT INTO users(email, role, created_at) VALUES ('member','user','0')"
            )
            auth_keys = [] if state == "empty" else ["prior", "prior2"]
            conn.executemany(
                "INSERT INTO permissions VALUES ('member', ?, '0')",
                [(k,) for k in auth_keys],
            )
        if state == "deleted":
            conn.execute("INSERT INTO deleted_users VALUES ('member','0')")
    startup = []
    for node in ast.parse(raw).body:
        if (
            (
                isinstance(node, ast.Assign)
                and getattr(node.targets[0], "id", "")
                in {"SECTIONS", "PERMISSIONS_HTML"}
            )
            or (
                isinstance(node, ast.FunctionDef)
                and node.name
                in {
                    "allowed",
                    "all_access_items",
                    "ensure_seed_users",
                    "visible_sections",
                    "require_access",
                    "permissions",
                    "update_permissions",
                }
            )
            or (isinstance(node, ast.Import) and node.names[0].name == "family_notes")
            or (
                isinstance(node, ast.Expr)
                and ast.unparse(node).startswith("family_notes.register(")
            )
        ):
            exec(compile(ast.Module([node], []), "portal", "exec"), scope)  # noqa: S102
        elif isinstance(node, ast.Expr) and ast.unparse(node).startswith(
            ("family_notes.migrate", "ensure_seed_users(")
        ):
            startup.append(node)

    def boot():
        exec(compile(ast.Module(startup, []), "startup", "exec"), scope)  # noqa: S102

    return scope, auth, boot


@pytest.mark.parametrize("state", ["missing", "deleted"])
def test_startup_does_not_create_collaborator(tmp_path, monkeypatch, state):
    _, auth, boot = portal(tmp_path, monkeypatch, state)
    boot()
    assert auth.user("member") is None
    assert auth.was_deleted("member") is (state == "deleted")
    assert auth.permissions_for("member") == set()


def test_auth_init_app_preserves_existing_account_role(tmp_path, monkeypatch):
    scope, auth, _ = portal(tmp_path, monkeypatch)
    with auth.connect() as conn:
        conn.execute(
            "UPDATE users SET password_hash=?, role=?, confirmed_at=? WHERE email=?",
            ("preserved-hash", "editor", "2024-01-01", "member"),
        )
    auth.set_permissions("member", ["prior"])
    scope["ADMIN_EMAILS"] = {"member"}

    auth.init_app(scope["app"])

    user = auth.user("member")
    assert user["password_hash"] == "preserved-hash"
    assert user["role"] == "editor"
    assert user["confirmed_at"] == "2024-01-01"
    assert auth.user("owner")["role"] == "admin"
    assert auth.permissions_for("member") == {"prior"}


@pytest.mark.parametrize("permissions", [[], ["prior", "prior2"], [KEY]])
@pytest.mark.parametrize("field", ["password_hash", "role", "permissions"])
def test_startup_preserves_collaborator(tmp_path, monkeypatch, permissions, field):
    _, auth, boot = portal(tmp_path, monkeypatch)
    with auth.connect() as conn:
        conn.executemany(
            "UPDATE users SET password_hash=? WHERE email=?",
            [("owner-test-hash", "owner"), ("member-test-hash", "member")],
        )
        conn.execute("UPDATE users SET role='editor' WHERE email='member'")
    auth.set_permissions("member", permissions)
    before = (
        auth.permissions_for("member")
        if field == "permissions"
        else auth.user("member")[field]
    )

    boot()

    after = (
        auth.permissions_for("member")
        if field == "permissions"
        else auth.user("member")[field]
    )
    assert after == before


def test_journal_requires_manual_assignment_through_permissions(tmp_path, monkeypatch):
    scope, auth, boot = portal(tmp_path, monkeypatch)
    boot()
    app = scope["app"]
    app.config.update(TESTING=True, SECRET_KEY=os.urandom(32))
    admin = app.test_client()
    member = app.test_client()
    with admin.session_transaction() as state:
        state["user_email"] = "owner"
    with member.session_transaction() as state:
        state["user_email"] = "member"

    catalog = admin.get("/permissions")
    assert catalog.status_code == 200
    assert 'name="access_key" value="family-notes"' in catalog.text
    for path in (URL, URL + "/export.json"):
        assert admin.get(path).status_code == 200
        assert member.get(path).status_code == 403
    grant = {"email": "member", "access_key": ["prior", "prior2", KEY]}
    assert member.post("/permissions", data=grant).status_code == 403
    assert admin.post("/permissions", data=grant).status_code == 302
    boot()
    assert auth.permissions_for("member") == {"prior", "prior2", KEY}
    for path in (URL, URL + "/export.json"):
        assert member.get(path).status_code == 200

    grant["access_key"].remove(KEY)
    assert admin.post("/permissions", data=grant).status_code == 302
    boot()
    assert auth.permissions_for("member") == {"prior", "prior2"}
    assert member.get(URL).status_code == 403


EXPORT = URL + "/export.json"


@pytest.fixture
def app(tmp_path, monkeypatch):
    scope, auth, boot = portal(tmp_path, monkeypatch)
    boot()
    auth.set_permissions("member", [KEY])
    app = scope["app"]
    app.config.update(TESTING=True, SECRET_KEY=os.urandom(32))
    app.add_url_rule("/login", "login", lambda: "")
    return app


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", URL),
        ("POST", URL),
        ("GET", EXPORT),
        ("HEAD", URL),
        ("HEAD", EXPORT),
        ("OPTIONS", URL),
        ("OPTIONS", EXPORT),
    ],
)
def test_private(app, method, path):
    client = app.test_client()
    response = client.open(path, method=method)
    assert response.status_code == 302 and response.location.startswith("/login")
    with client.session_transaction() as state:
        state["user_email"] = "other"
    assert client.open(path, method=method).status_code == 403


@pytest.fixture
def client(app):
    client = app.test_client()
    with client.session_transaction() as state:
        state["user_email"] = "member"
    return client


@pytest.mark.parametrize("token", ["", "wrong", "ñ"])
def test_csrf(client, token):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    page = client.get(URL)
    assert page.status_code == 200 and page.cache_control.no_store
    assert datetime.now(ZoneInfo("Europe/Madrid")).date().isoformat() in page.text
    assert "maxlength" not in page.text and page.text.count('type="radio"') == 2
    headers = {"X-CSRF-Token": token} if token else {}
    assert client.post(URL, json={}, headers=headers).status_code == 403


def csrf_from(page):
    match = re.search(r'data-token="([0-9a-f]+)"', page.text)
    assert match is not None
    return match.group(1)


def test_two_first_gets_for_same_login_share_csrf_token(app):
    seed = app.test_client()
    with seed.session_transaction() as state:
        state["user_email"] = "member"
    cookie = seed.get_cookie(app.config["SESSION_COOKIE_NAME"]).value
    clients = [app.test_client(), app.test_client()]
    for current in clients:
        current.set_cookie(app.config["SESSION_COOKIE_NAME"], cookie)
    pages = [current.get(URL) for current in clients]
    tokens = [csrf_from(page) for page in pages]
    assert tokens[0] == tokens[1]
    saved = clients[1].post(URL, json=VALID, headers={"X-CSRF-Token": tokens[0]})
    assert saved.status_code == 201


def test_csrf_token_from_other_authorized_account_is_rejected(app):
    client = app.test_client()
    with client.session_transaction() as state:
        state["user_email"] = "member"
    token = csrf_from(client.get(URL))
    with client.session_transaction() as state:
        state["user_email"] = "owner"
    response = client.post(URL, json=VALID, headers={"X-CSRF-Token": token})
    assert response.status_code == 403


def submit(client, data):
    token = csrf_from(client.get(URL))
    return client.post(URL, json=data, headers={"X-CSRF-Token": token})


VALID = {"author": "Enrique", "occurred_on": "2024-02-29", "body": "x"}


@pytest.mark.parametrize(
    "field,value",
    [
        ("author", None),
        ("author", "x"),
        ("author", []),
        ("occurred_on", None),
        ("occurred_on", "2023-02-29"),
        ("occurred_on", "20240229"),
        ("occurred_on", 1),
        ("body", None),
        ("body", ""),
        ("body", "  "),
        ("body", 1),
        ("body", chr(0xD800)),
    ],
)
def test_invalid(client, field, value):
    payload = VALID.copy()
    if value is None:
        del payload[field]
    else:
        payload[field] = value
    assert submit(client, payload).status_code == 400


def test_shared_roundtrip(client):
    from datetime import datetime

    text = "  <script>1</script>\r\n" + "ñ🪐漢字\n" * 120000 + "\t '  "
    first = dict(VALID, body=text)
    second = dict(VALID, author="Gabi")
    before = datetime.now(UTC)
    assert submit(client, dict(first, created_at="x")).status_code == 201
    with client.session_transaction() as state:
        state["user_email"] = "owner"
    assert submit(client, second).status_code == 201
    page = client.get(URL)
    assert "&lt;script&gt;1&lt;/script&gt;" in page.text
    assert "<script>1</script>" not in page.text
    result = client.get(EXPORT)
    assert result.cache_control.no_store and result.is_json
    assert result.headers["Content-Disposition"].startswith("attachment;")
    assert len(result.json) == 2
    for record, original in zip(result.json, (first, second)):
        assert (
            before
            <= datetime.fromisoformat(record.pop("created_at"))
            <= datetime.now(UTC)
        )
        assert record == original


@pytest.mark.parametrize("width", [360, 390, 768])
def test_mobile(client, width):
    import json

    from playwright.sync_api import sync_playwright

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
            status=res.status_code,
            content_type=res.content_type,
            body=res.data,
            headers={
                "Content-Disposition": res.headers.get("Content-Disposition", "inline")
            },
        )

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        page = browser.new_page(
            viewport={"width": width, "height": 780}, is_mobile=True, has_touch=True
        )
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", serve)
        page.set_default_timeout(3000)
        page.goto("http://localhost" + URL)
        assert page.evaluate("document.documentElement.scrollWidth") == width
        page.locator("fieldset label").last.click()
        page.locator("[type=date]").fill("2024-01-02")
        body = "ñ\n" + "x" * 700
        page.locator("textarea").fill(body)
        page.get_by_role("button", name="Guardar entrada").click()
        page.get_by_text("Entrada guardada.").wait_for()
        assert page.locator("article p").text_content() == body
        assert page.evaluate("document.documentElement.scrollWidth") == width
        with page.expect_download() as download:
            page.locator('a[href$=".json"]').click()
        (record,) = json.loads(download.value.path().read_bytes())
        assert record["occurred_on"] == "2024-01-02" and record["body"] == body
        assert record["author"] == "Gabi" and not errors
        browser.close()


def test_build_recipe():
    root = Path(__file__).parent
    assert (root / "Dockerfile").is_file()
    recipe = (root / "Dockerfile").read_text().splitlines()
    assert (
        recipe[0]
        == "FROM registry.fly.io/enriqwe-hub@sha256:5e2a6e2ea6bba3908331cecf77f7d86fde132510f0a64b2bd19f4935e978cd7e"
    )
    assert all(line.startswith(("COPY ", "RUN ")) for line in recipe[1:])
    for name in ("overlay.py", "family_notes.py", "templates/family_notes.html"):
        assert f"COPY {name} /home/flow/.openclaw/workspace/enriqwe/{name}" in recipe
    from overlay import transform

    with pytest.raises(ValueError):
        transform(b"wrong base", (SOURCE / "auth_core.py").read_bytes())


@pytest.mark.parametrize("which", ["dashboard", "auth"])
def test_source_guard(which):
    import overlay

    dashboard = (SOURCE / "dashboard_server.py").read_bytes()
    auth = (SOURCE / "auth_core.py").read_bytes()
    with pytest.raises(ValueError, match=which):
        overlay.transform(
            dashboard + b"!" * (which == "dashboard"), auth + b"!" * (which == "auth")
        )


@pytest.mark.parametrize("copies", [0, 2])
def test_anchors(copies, monkeypatch):
    import overlay

    raw = (SOURCE / "dashboard_server.py").read_bytes()
    auth = (SOURCE / "auth_core.py").read_bytes()
    assert hasattr(overlay, "PATCHES") and overlay.PATCHES
    for anchor, _ in overlay.PATCHES:
        changed = raw.replace(anchor.encode(), anchor.encode() * copies)
        monkeypatch.setattr(overlay, "EXPECTED", sha256(changed).hexdigest())
        with pytest.raises(ValueError, match="anchor"):
            overlay.transform(changed, auth)


@pytest.mark.parametrize("copies", [0, 2])
def test_auth_anchors(copies, monkeypatch):
    import overlay

    auth = (SOURCE / "auth_core.py").read_bytes()
    assert hasattr(overlay, "AUTH_PATCHES") and overlay.AUTH_PATCHES
    for anchor, _ in overlay.AUTH_PATCHES:
        changed = auth.replace(anchor.encode(), anchor.encode() * copies)
        monkeypatch.setattr(overlay, "AUTH_EXPECTED", sha256(changed).hexdigest())
        with pytest.raises(ValueError, match="auth patch anchor"):
            overlay.transform_auth(changed)


@pytest.mark.parametrize("draft", ["next", "same"])
def test_server_snapshot(client, app, draft):
    from playwright.sync_api import sync_playwright

    for i in range(20):
        assert submit(client, dict(VALID, body=str(i))).status_code == 201
    other = app.test_client()
    with other.session_transaction() as state:
        state["user_email"] = "owner"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        page = browser.new_page()
        page.set_default_timeout(3000)
        snapshots = []

        def serve(route):
            req = route.request
            assert req.url == "http://localhost" + URL
            if req.method == "POST":
                res = client.post(
                    URL,
                    json=req.post_data_json,
                    headers={"X-CSRF-Token": req.headers["x-csrf-token"]},
                )
                snapshots.append(res)
                page.locator("textarea").fill("edited")
                page.locator("textarea").fill(draft)
            else:
                res = client.get(URL)
            route.fulfill(
                status=res.status_code, content_type=res.content_type, body=res.data
            )

        page.route("**/*", serve)
        page.goto("http://localhost" + URL)
        assert page.locator("article").count() == 20
        page.locator("fieldset label").last.click()
        page.locator("textarea").fill("same")
        text = "<b>0</b>"
        assert submit(other, dict(VALID, body=text)).status_code == 201
        page.get_by_role("button", name="Guardar entrada").click()
        page.get_by_text("Los cambios posteriores", exact=False).wait_for()
        expected = ["same", text] + [str(i) for i in range(19, 1, -1)]
        assert page.locator("textarea").input_value() == draft
        assert page.locator("article p").all_text_contents() == expected
        assert page.locator("article b").count() == 0
        assert [row["body"] for row in snapshots[0].json["entries"]] == expected
        assert snapshots[0].cache_control.no_store
        browser.close()


def test_latest_response(client):
    response = submit(client, VALID)
    assert response.json.get("entries") == client.get(EXPORT).json
    assert response.cache_control.no_store


def test_smoke_uses_fixed_database():
    smoke = Path(__file__).with_name("smoke_container.py").read_text()
    assert "journal.DATABASE = " not in smoke
    assert "/data/enriqwe-state/family-notes/family-notes.sqlite3" in smoke
    assert "tmpfs" in smoke
