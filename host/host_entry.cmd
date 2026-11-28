@echo off
rem Native messaging host wrapper. Chrome execs this; it runs the Python
rem host loop on stdio. Prefers `python` on PATH, falls back to the py
rem launcher. Do not add any other output to this file — stdout is the
rem native messaging channel.
where python >nul 2>nul
if %errorlevel%==0 (
  python "%~dp0host_entry.py"
) else (
  py -3 "%~dp0host_entry.py"
)
