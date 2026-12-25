@echo off
setlocal
pushd "%~dp0.." || exit /b 1
".venv\Scripts\python.exe" -X utf8 scripts\setup_dida.py && ".venv\Scripts\python.exe" -X utf8 -m ai_daily_digest dida due
set "result=%errorlevel%"
popd
pause
exit /b %result%
