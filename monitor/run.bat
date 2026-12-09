@echo off
cd /d %~dp0
set PY=
for %%v in (3.12 3.11 3.10 3.9) do (
  py -%%v --version >nul 2>nul && set PY=py -%%v
  if defined PY goto found
)
:found
if not defined PY (
  echo Python 3.9-3.12 not found. Please install Python first.
  pause
  exit /b 1
)
if not exist .venv (
  %PY% -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)
.venv\Scripts\python.exe app.py
pause