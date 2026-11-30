"""Shared Windows vault transaction lock; coordinates directory/.lock."""
import contextlib
import msvcrt
import os
from pathlib import Path
import time
try:
    from ._vault_acl import restrict_directory
except ImportError:
    from _vault_acl import restrict_directory

class CredentialError(RuntimeError):
    def __init__(self):
        super().__init__('Encrypted Google credentials unavailable; provision or reauthorize this profile')

def reject_reparse(path):
    for p in (Path(path), *Path(path).parents):
        if p.exists() and getattr(p.lstat(), 'st_file_attributes', 0) & 0x400:
            raise CredentialError()

@contextlib.contextmanager
def vault_lock(directory):
    directory = Path(directory).absolute()
    reject_reparse(directory)
    directory.mkdir(parents=True, exist_ok=True)
    restrict_directory(directory)
    lock = directory / '.lock'
    reject_reparse(lock)
    with lock.open('a+b') as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        deadline = time.monotonic() + 10
        while True:
            try:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise CredentialError() from None
                time.sleep(.02)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
