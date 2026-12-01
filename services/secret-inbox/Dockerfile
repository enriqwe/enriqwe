FROM registry.fly.io/enriqwe-hub@sha256:c0271e426b9284dc774eef406a96ee7f8ba15db66b22aa1f74c0d0fc29992813
RUN python -c "from pathlib import Path; import hashlib; p=Path('/home/flow/.openclaw/workspace/enriqwe'); assert hashlib.sha256((p/'secret_inbox_web.py').read_bytes()).hexdigest() == 'c53458df94e556374edb7fbd18543cf4d15b9e24861f3ba6c5d67469ecaab033'; assert hashlib.sha256((p/'dashboard_server.py').read_bytes()).hexdigest() == 'de246c48a628c274a48f2e0024f2fbaf38b1e00a956e35b2f13416a75b9a738a'"
COPY secret_inbox_web.py /home/flow/.openclaw/workspace/enriqwe/secret_inbox_web.py
COPY templates/secret_inbox.html /home/flow/.openclaw/workspace/enriqwe/templates/secret_inbox.html
COPY inbox_static/intake.css /home/flow/.openclaw/workspace/enriqwe/inbox_static/intake.css
COPY inbox_static/intake.js /home/flow/.openclaw/workspace/enriqwe/inbox_static/intake.js
