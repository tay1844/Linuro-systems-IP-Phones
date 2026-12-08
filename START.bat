@echo off
title IP Phone Document System - keep this window open
cd /d "%~dp0"
if not exist "app.py" goto notextracted
if not exist ".venv\ready.txt" goto setup
".venv\Scripts\python.exe" -c "import flask, waitress" >nul 2>nul && goto run

:setup
echo Setting up for the first time. This can take a few minutes...
call :findpython
if defined PY goto makeenv
where winget >nul 2>nul || goto nopython
echo Installing Python (free, from the Windows package service). Internet is needed.
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
call :findpython
if not defined PY goto nopython

:makeenv
if exist ".venv" rmdir /s /q ".venv"
"%PY%" -m venv .venv || goto fail
".venv\Scripts\python.exe" -m pip install --no-index --find-links wheels -r requirements.txt colorama && goto done
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
:done
echo ok> ".venv\ready.txt"
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\IP Phone System.lnk');$s.TargetPath=(Get-Location).Path+'\START.bat';$s.WorkingDirectory=(Get-Location).Path;$s.Save()" >nul 2>nul

:run
".venv\Scripts\python.exe" app.py
if errorlevel 1 goto fail
exit /b

:findpython
set "PY="
for /f "delims=" %%i in ('py -3.12 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%i"
if not defined PY if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set "PY=%LocalAppData%\Programs\Python\Python312\python.exe"
if not defined PY if exist "%ProgramFiles%\Python312\python.exe" set "PY=%ProgramFiles%\Python312\python.exe"
exit /b

:notextracted
echo Please right-click the zip file, choose "Extract All", then run START from the extracted folder.
pause
exit /b

:nopython
echo.
echo Python could not be installed automatically.
echo Install "Python 3.12 (64-bit)" from the page that opens, then double-click START again.
start "" "https://www.python.org/downloads/windows/"
pause
exit /b

:fail
echo.
echo Something went wrong. Take a photo or screenshot of this window and send it for help.
pause
