@echo off
rem Runs the radio on this PC: http://localhost:9082   (data is kept in .localdata)
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  python -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)
set RADIO_DATA=.localdata
set RADIO_PORT=9082
set RADIO_HOST=127.0.0.1
start "" http://localhost:9082
.venv\Scripts\python.exe -m app.server
