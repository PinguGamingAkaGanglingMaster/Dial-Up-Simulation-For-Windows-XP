@echo off
title XP Dial-Up Modem
set CYGWIN=
if exist "C:\cygwin\bin\bash.exe" set CYGWIN=C:\cygwin
if not defined CYGWIN if exist "C:\cygwin64\bin\bash.exe" set CYGWIN=C:\cygwin64
if not defined CYGWIN (
  echo Cygwin not found in C:\cygwin or C:\cygwin64
  pause
  exit /b 1
)
echo ============================================================
echo   WARNING: Install Cygwin FIRST and build the slirp file
echo   BEFORE starting this modem. If Cygwin/slirp is missing,
echo   the modem will FAIL to start and XP will not connect.
echo   See the README tutorial (Step 1) for instructions.
echo ============================================================
echo ============================================================
echo   Balkan Online Customer Service - Live Agent Working Hours
echo   Monday to Friday, 09:00-18:00 Bulgarian time
echo   USA: 2:00 AM-11:00 AM Eastern / 1:00 AM-10:00 AM Central
echo        12:00 AM-9:00 AM Mountain / 11:00 PM-8:00 AM Pacific
echo   Outside working hours: voicemail answers instead.
echo ============================================================
echo Found Cygwin at %CYGWIN%
echo Stopping any old ATduck...
"%CYGWIN%\bin\bash.exe" -l -c "pkill -f atduck; sleep 1; true"
echo Starting ATduck modem on 127.0.0.1:5555 ...
start "ATduck Modem - leave open" "%CYGWIN%\bin\bash.exe" -l -c "cd ~/atduck && ./atduck -l localhost:5555"
timeout /t 2 /nobreak >nul
if exist "%~dp0xp-dialtone-proxy.py" (
  if not exist "%~dp0dialup-sound.wav" echo WARNING: dialup-sound.wav missing - synthesized sound will play instead.
  echo Starting dial-tone proxy on 127.0.0.1:5556 ...
  echo Leave this window open. Press Ctrl+C to stop the proxy.
  cd /d "%~dp0"
  python xp-dialtone-proxy.py --profile usr --wait-for-sound --busy-chance 30
) else (
  echo ATduck is running in its own window. Leave it open.
  echo xp-dialtone-proxy.py not found next to this file, so no dial tone proxy started.
  pause
)
