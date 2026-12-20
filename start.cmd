@echo off
rem Starts the bambu MCP server. The venv lives in %USERPROFILE%\.venvs\bambu-lab (outside synced folders);
rem it is created on first run and re-synced whenever requirements.txt changes. stdout is the MCP channel: everything else goes to stderr.
rem   start.cmd          run the server (used by .mcp.json)
rem   start.cmd setup    only create/update the venv (run once by hand on a new PC: first install takes a minute)
setlocal
set "HERE=%~dp0"
set "VENV=%USERPROFILE%\.venvs\bambu-lab"
set "PY=%VENV%\Scripts\python.exe"

if not exist "%PY%" (
  echo bambu MCP: creating venv in %VENV% 1>&2
  py -3.12 -m venv "%VENV%" 1>&2 2>nul || py -3 -m venv "%VENV%" 1>&2 || python -m venv "%VENV%" 1>&2
)
if not exist "%PY%" (
  echo bambu MCP: Python 3 not found - install Python 3.12 from python.org, then run start.cmd setup 1>&2
  exit /b 1
)
fc /b "%HERE%requirements.txt" "%VENV%\requirements.txt" >nul 2>&1
if errorlevel 1 (
  echo bambu MCP: installing requirements 1>&2
  "%PY%" -m pip install -q --disable-pip-version-check -r "%HERE%requirements.txt" 1>&2 && copy /y "%HERE%requirements.txt" "%VENV%\requirements.txt" >nul
)
if /i "%~1"=="setup" (
  echo bambu MCP: venv ready 1>&2
  exit /b 0
)
"%PY%" -I "%HERE%server.py"
