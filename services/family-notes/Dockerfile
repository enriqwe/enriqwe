FROM registry.fly.io/enriqwe-hub@sha256:e32699927b2922544777a5ab32aff511e3725203ab81ff24d8748724694a5ebf
COPY overlay.py /home/flow/.openclaw/workspace/enriqwe/overlay.py
COPY family_notes.py /home/flow/.openclaw/workspace/enriqwe/family_notes.py
COPY templates/family_notes.html /home/flow/.openclaw/workspace/enriqwe/templates/family_notes.html
RUN python /home/flow/.openclaw/workspace/enriqwe/overlay.py && python -m py_compile /home/flow/.openclaw/workspace/enriqwe/dashboard_server.py /home/flow/.openclaw/workspace/enriqwe/auth_core.py /home/flow/.openclaw/workspace/enriqwe/family_notes.py && rm /home/flow/.openclaw/workspace/enriqwe/overlay.py
