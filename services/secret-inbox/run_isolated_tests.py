"""Run synthetic tests with hard guards against live storage/network access."""
from pathlib import Path
import os
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
SCRATCH = Path(os.environ['TMPDIR']).resolve()
# Do not install an audit hook into the production process; this runner is test-only.
sys.dont_write_bytecode = True

def guard(event, args):
    if event == 'socket.connect':
        raise RuntimeError('test_network_forbidden')
    if event in {'open', 'sqlite3.connect'}:
        raw = args[0]
        if isinstance(raw, (str, bytes, os.PathLike)):
            path = Path(os.fsdecode(raw)).resolve()
            if path.suffix.lower() in {'.dpapi', '.sqlite', '.sqlite3', '.db'} and not path.is_relative_to(SCRATCH):
                raise RuntimeError('test_live_storage_forbidden')
            if event == 'open':
                mode, flags = args[1:3]
                writing = (isinstance(mode, str) and any(c in mode for c in 'wa+')) or (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
                if writing and not path.is_relative_to(SCRATCH):
                    raise RuntimeError('test_external_write_forbidden')
    if event in {'os.mkdir', 'os.remove', 'os.rmdir', 'os.chmod', 'os.rename'}:
        for raw in args[:2] if event == 'os.rename' else args[:1]:
            if isinstance(raw, (str, bytes, os.PathLike)) and not Path(os.fsdecode(raw)).resolve().is_relative_to(SCRATCH):
                raise RuntimeError('test_external_mutation_forbidden')
    if event == 'subprocess.Popen':
        import subprocess
        expected = [['node', str(ROOT/'tests'/name), str(ROOT/'inbox_static'/'intake.js')]
                    for name in ('browser_intake.cjs', 'browser_receipts.cjs', 'browser_login_form.cjs')]
        if args[1] not in expected and args[1] not in [subprocess.list2cmdline(cmd) for cmd in expected]:
            raise RuntimeError('test_subprocess_forbidden')

sys.addaudithook(guard)
# Prove the guards before discovering any test. Never performs a real read.
for event, args in [('open', (str(Path.home()/'live.dpapi'), 'r', 0)),
                    ('sqlite3.connect', (str(Path.home()/'live.sqlite'),)),
                    ('socket.connect', (None, ('enriqwe.es',443)))]:
    try:
        guard(event, args)
    except RuntimeError:
        pass
    else:
        raise RuntimeError('test_guard_failed')
sys.path.insert(0, str(ROOT))
suite = unittest.defaultTestLoader.discover(str(ROOT/'tests'))
result = unittest.TextTestRunner(verbosity=2).run(suite)
print('Isolation: live DPAPI/SQLite denied; Python network denied; synthetic scratch only.')
raise SystemExit(0 if result.wasSuccessful() else 1)
