@echo off
rem Native messaging host wrapper. Chrome execs this; it runs the Python
rem host loop on stdio. Prefers the `py -3` launcher (always Python 3),
rem falls back to `python` on PATH (must be 3.8+). Do not add any other
rem output to this file - stdout is the native messaging channel.
rem NOTE: use `if errorlevel` (not %errorlevel%) inside blocks - the
rem variable form is expanded when the block is parsed, before the command
rem in the block has run.
where py >nul 2>nul
if not errorlevel 1 (
  py -3 "%~dp0host_entry.py"
  if not errorlevel 1 exit /b
)
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if errorlevel 1 (
  echo ERROR: Python 3.8+ not found. Install Python or add it to PATH. 1>&2
  exit /b 1
)
python "%~dp0host_entry.py"
