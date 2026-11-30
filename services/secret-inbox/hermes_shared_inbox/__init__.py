"""Self-contained bulk inbox source, separate from every private dpapi source.

No tools, prompts, network, environment writes, or credential-store discovery.
"""
from pathlib import Path
from agent.secret_sources.base import ErrorKind, FetchResult, SecretSource

from .journal import JOURNAL, validate_store



class SharedInboxSource(SecretSource):
    name = 'shared_inbox'
    label = 'Shared Windows DPAPI inbox'
    shape = 'bulk'
    scheme = 'shared-inbox'

    def config_schema(self):
        return {
            'enabled': {'type': 'bool', 'default': False, 'description': 'Enable shared inbox bulk source'},
            'file': {'type': 'str', 'default': '', 'description': 'Absolute dedicated shared DPAPI store path'},

        }

    def fetch(self, cfg, home_path):
        result = FetchResult()
        try:
            if not isinstance(cfg, dict) or not isinstance(cfg.get('file'), str):
                return result.fail('shared_inbox_not_configured', ErrorKind.NOT_CONFIGURED)
            path = Path(cfg['file'])

            # Flow/default home can be the Hermes root that CONTAINS the shared
            # directory. The dedicated journal, not ancestry, identifies a store.
            if not path.is_absolute() or '..' in path.parts:
                return result.fail('shared_inbox_not_configured', ErrorKind.NOT_CONFIGURED)

            from . import dpapi_store as store
            from ._vault_lock import reject_reparse
            reject_reparse(path)
            values = store.read_store(path)
            # Use exactly the receiver's locked write/readback policy. Invalid
            # receipts or metadata invalidate the entire snapshot, not one entry.
            try:
                validate_store(values)
            except ValueError:
                return result.fail('shared_inbox_invalid', ErrorKind.REF_INVALID)
            pending = {name: value for name, value in values.items() if name != JOURNAL}
            # Publish only after validating every entry, never a partial environment.
            result.secrets.update(pending)
            return result
        except Exception:
            # Never include exception text: it can contain plaintext/parser input.
            return FetchResult().fail('shared_inbox_unavailable', ErrorKind.INTERNAL)


def register(ctx):
    ctx.register_secret_source(SharedInboxSource())
