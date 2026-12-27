"""Build-time only: refuse any portal source other than the verified base."""

from hashlib import sha256
from pathlib import Path

EXPECTED = "de246c48a628c274a48f2e0024f2fbaf38b1e00a956e35b2f13416a75b9a738a"
TILE = """            {
                "key": "family-notes",
                "name": "Diario",
                "description": "Escribir y consultar entradas privadas.",
                "url": "/family-notes",
                "accent": "#137063",
                "icon": "📓",
            },
"""


AUTH_EXPECTED = "b9d09805b652a0030fa7afcf989c8509f842092ba45c480a9a5fbf94abec9938"
AUTH_PATCHES = (
    (
        "            for email in ADMIN_EMAILS:\n                conn.execute(\"UPDATE users SET role = 'admin' WHERE email = ?\", (email,))\n",
        "            # Preserve stored account roles during portal startup.\n",
    ),
)
CARD = '            {\n                "key": "palabrotas",'
START = "\nensure_seed_users()\n"
PATCHES = (
    (CARD, TILE + CARD),
    # Keep account changes in the existing administration UI, not startup.
    (
        START,
        "\nimport family_notes\nfamily_notes.register(app, auth, require_access)\n",
    ),
)


def transform_auth(raw: bytes) -> bytes:
    if sha256(raw).hexdigest() != AUTH_EXPECTED:
        raise ValueError("Unexpected auth source")
    text = raw.decode()
    for anchor, replacement in AUTH_PATCHES:
        if text.count(anchor) != 1:
            raise ValueError("Missing or ambiguous auth patch anchor")
        text = text.replace(anchor, replacement, 1)
    compile(text, "auth_core.py", "exec")
    return text.encode()


def transform(raw: bytes, auth: bytes) -> bytes:
    if sha256(raw).hexdigest() != EXPECTED:
        raise ValueError("Unexpected dashboard source")
    transform_auth(auth)
    text = raw.decode()
    for anchor, replacement in PATCHES:
        if text.count(anchor) != 1:
            raise ValueError("Missing or ambiguous patch anchor")
        text = text.replace(anchor, replacement, 1)
    compile(text, "dashboard_server.py", "exec")
    return text.encode()


if __name__ == "__main__":
    dashboard = Path(__file__).with_name("dashboard_server.py")
    auth_core = dashboard.with_name("auth_core.py")
    dashboard_source = dashboard.read_bytes()
    auth_source = auth_core.read_bytes()
    transformed_dashboard = transform(dashboard_source, auth_source)
    transformed_auth = transform_auth(auth_source)
    dashboard.write_bytes(transformed_dashboard)
    auth_core.write_bytes(transformed_auth)
