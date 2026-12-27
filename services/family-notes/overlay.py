"""Build-time only: verify the current production portal without mutating it."""

import ast
from hashlib import sha256
from pathlib import Path

EXPECTED = "0e29a56dd8338171b31a7b387b8079a799369065b7478b726e650aff08eac783"
AUTH_EXPECTED = "78674eb329ffc2b362f7bb0f94b589a829d01aa088edf37fc40529c03e42449e"
TILE = '"key": "family-notes"'
IMPORT = "import family_notes"
REGISTER = "family_notes.register(app, auth, require_access)"


def transform_auth(raw: bytes) -> bytes:
    if sha256(raw).hexdigest() != AUTH_EXPECTED:
        raise ValueError("Unexpected auth source")
    return raw


def transform(raw: bytes, auth: bytes) -> bytes:
    if sha256(raw).hexdigest() != EXPECTED:
        raise ValueError("Unexpected dashboard source")
    transform_auth(auth)
    text = raw.decode("utf-8")
    if any(text.count(marker) != 1 for marker in (TILE, IMPORT, REGISTER)):
        raise ValueError("Unexpected dashboard integration")
    tree = ast.parse(text)
    if any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "ensure_seed_users"
        for node in ast.walk(tree)
    ):
        raise ValueError("Unexpected startup seed call")
    return raw


if __name__ == "__main__":
    dashboard = Path(__file__).with_name("dashboard_server.py")
    auth_core = dashboard.with_name("auth_core.py")
    transform(dashboard.read_bytes(), auth_core.read_bytes())
