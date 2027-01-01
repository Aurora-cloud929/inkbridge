@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -STA -ExecutionPolicy RemoteSigned -File "%~dp0Import-OneNote.ps1"
set "result=%errorlevel%"
if not "%result%"=="0" echo Import did not finish. Read the error above and README.txt.
pause
exit /b %result%
