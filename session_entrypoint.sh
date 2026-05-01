#!/bin/bash
set -e

cd /home/computeruse

export WIDTH="${WIDTH:-1024}"
export HEIGHT="${HEIGHT:-768}"
export DISPLAY_NUM="${DISPLAY_NUM:-1}"
export DISPLAY=":${DISPLAY_NUM}"

# Start the headless desktop (Xvfb → mutter → tint2 → x11vnc)
./start_all.sh

# Start noVNC (WebSocket bridge for browser-based VNC access)
./novnc_startup.sh

# PYTHONPATH layout:
#   /home/computeruse          → makes `import computer_use_demo` resolve to
#                                the package we copied from computer-use-demo/
#                                (loop.py uses relative imports, so the package
#                                directory must be a proper Python package on the path)
#   /home/computeruse/backend  → makes `import app` resolve to our FastAPI code
export PYTHONPATH="/home/computeruse:/home/computeruse/backend"

cd /home/computeruse/backend
exec uvicorn app.runtime_main:app --host 0.0.0.0 --port 8000
