# DPAPI attribution

The core DPAPI adapter and flat-map storage module derive from
[Yicheng-Mark/hermes-windows-plugins/dpapi-secrets](https://github.com/Yicheng-Mark/hermes-windows-plugins/tree/5bad3fb2baf04ce6befecfefce6d14f4c9c98934/dpapi-secrets),
installed catalog ref `5bad3fb2baf04ce6befecfefce6d14f4c9c98934`, version 0.1.0, MIT licensed. The original MIT copyright and
permission notice is retained in `hermes_shared_inbox/LICENSE.dpapi`.
`dpapi_store.py` adapts its flat-map store for strict duplicate-rejecting JSON,
shared journal validation and exclusive bootstrap publication. No provider data,
configuration or vault files are included. `dpapi.py` and the retained license
were independently matched against that exact upstream ref. `_vault_acl.py` and
`_vault_lock.py` are local integration additions, preserved unchanged from the
authorized receiver candidate; they are not claimed to exist at the upstream ref.

The previous local integration and native Windows fixtures were preserved before
this subtree was assembled. Production web-module bytes matched that preserved
candidate exactly before repair; the rest of the dashboard is inherited from the
immutable production image and is not redistributed as source by this overlay.
