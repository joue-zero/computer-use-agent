#!/bin/bash
set -e

cd /home/computeruse

export WIDTH="${WIDTH:-1024}"
export HEIGHT="${HEIGHT:-768}"
export DISPLAY_NUM="${DISPLAY_NUM:-1}"

./start_all.sh
./novnc_startup.sh

export PYTHONPATH="/home/computeruse/backend"
cd /home/computeruse/backend

exec uvicorn app.runtime_main:app --host 0.0.0.0 --port 8000

