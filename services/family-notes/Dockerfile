FROM registry.fly.io/enriqwe-hub@sha256:5e2a6e2ea6bba3908331cecf77f7d86fde132510f0a64b2bd19f4935e978cd7e
COPY overlay.py /home/flow/.openclaw/workspace/enriqwe/overlay.py
COPY family_notes.py /home/flow/.openclaw/workspace/enriqwe/family_notes.py
COPY templates/family_notes.html /home/flow/.openclaw/workspace/enriqwe/templates/family_notes.html
RUN python /home/flow/.openclaw/workspace/enriqwe/overlay.py && python -m py_compile /home/flow/.openclaw/workspace/enriqwe/dashboard_server.py /home/flow/.openclaw/workspace/enriqwe/auth_core.py /home/flow/.openclaw/workspace/enriqwe/family_notes.py && rm /home/flow/.openclaw/workspace/enriqwe/overlay.py
