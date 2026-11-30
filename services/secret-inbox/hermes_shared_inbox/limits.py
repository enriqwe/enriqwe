"""Conservative shared Windows environment budget, in UTF-16 code units.

4096 per value; 16384 for the entire shared block (name=value NUL plus final
NUL). This reserves at least half of the traditional 32767-unit Windows block
for Hermes, the shell, and private/.env sources. Other sources can still exhaust
that headroom; the inbox cannot guarantee bounds on unrelated future writes.
"""
MAX_VALUE_UNITS = 4096
MAX_SHARED_UNITS = 16384


def validate_environment(entries):
    total = 1
    for name, value in entries.items():
        if not isinstance(name, str) or not isinstance(value, str) or not value or '\0' in value:
            raise ValueError('environment_bounds')
        size = len(value.encode('utf-16-le', errors='strict')) // 2
        if size > MAX_VALUE_UNITS:
            raise ValueError('environment_bounds')
        total += len(name.encode('utf-16-le', errors='strict')) // 2 + size + 2
    if total > MAX_SHARED_UNITS:
        raise ValueError('environment_bounds')
