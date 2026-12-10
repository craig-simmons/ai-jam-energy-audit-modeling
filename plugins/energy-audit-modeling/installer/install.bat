@echo off
rem ============================================================================
rem  Energy audit modeling - setup for any team member's machine
rem  Safe to re-run: it checks each piece first and skips what's already there.
rem
rem  Double-click: installs the per-user pieces and lists anything that needs
rem  IT (admin rights). Right-click > Run as administrator: installs only
rem  OpenStudio Application 1.11 from this folder, with no Python and nothing
rem  in the administrator's profile. Extra arguments go to setup\eam_setup.py
rem  (install.bat --with-docker also pulls the container image).
rem
rem  This file only makes sure Python 3.12 exists, then hands off to
rem  setup\eam_setup.py. It never changes the openstudio-modeling plugin.
rem ============================================================================
setlocal EnableExtensions
title Energy audit modeling setup
cd /d "%~dp0"

echo.
echo   Energy audit modeling setup
echo   ---------------------------

if not exist "setup\eam_setup.py" (
    echo.
    echo   !!  Setup files not found next to this file.
    echo       Download the folder from SharePoint to your computer, right-click the
    echo       zip ^> Extract All, then double-click install.bat in the extracted folder.
    goto :done_fail
)

rem Run as administrator (IT): install OpenStudio Application and nothing else. Every
rem other piece is per-user and belongs in the engineer's own account, not IT's.
rem --user skips this, for an engineer whose own account always runs elevated (UAC off).
set "FORCE_USER="
for %%A in (%*) do if /i "%%~A"=="--user" set "FORCE_USER=1"
if defined FORCE_USER goto :user_run
fltmc >nul 2>&1
if not errorlevel 1 goto :admin_run

:user_run

echo.
echo [0] Python 3.12
call :find_python
if defined PY (
    echo   OK  Found: "%PY%"
    goto :run_setup
)
set "PYINST="
for %%F in ("installers\python-3.12*-amd64.exe") do set "PYINST=%%~fF"
if not defined PYINST (
    echo   !!  Python 3.12 isn't installed and its installer isn't in the installers folder.
    goto :done_fail
)
echo   --  Installing Python 3.12 for this user only...
"%PYINST%" /quiet InstallAllUsers=0 InstallLauncherAllUsers=0 Include_launcher=1 PrependPath=1 Include_pip=1 Include_test=0 Shortcuts=0
call :find_python
if not defined PY (
    echo   !!  Python did not install. Run "%PYINST%" yourself,
    echo       choose "Install Now" ^(leave "for all users" unchecked^), then re-run this file.
    goto :done_fail
)
echo   OK  Installed: "%PY%"
rem This window still has the PATH from before the install; tell the self-check so it says "restart Claude".
set "EAM_PYTHON_JUST_INSTALLED=1"

:run_setup
"%PY%" -I "setup\eam_setup.py" %*
if errorlevel 1 goto :done_fail
echo.
pause
endlocal
exit /b 0

:admin_run
echo.
echo   Administrator run: installs OpenStudio Application 1.11 only.
echo.
echo [IT] OpenStudio Application 1.11
call :find_openstudio
if defined OSAPP (
    echo   OK  Already installed: "%OSAPP%"
    goto :admin_done
)
set "OSINST="
for %%F in ("installers\*OpenStudioApplication-1.11*.exe") do set "OSINST=%%~fF"
if not defined OSINST (
    echo   !!  The OpenStudio Application 1.11 installer isn't in the installers folder.
    echo       Re-download the whole folder from SharePoint.
    goto :admin_fail
)
echo   --  Starting %OSINST%
echo       Read and accept its license, keep the default folder, then close it.
start "" /wait "%OSINST%"
call :find_openstudio
if not defined OSAPP (
    echo   !!  OpenStudio Application 1.11 did not install.
    goto :admin_fail
)
echo   OK  Installed: "%OSAPP%"

:admin_done
echo.
echo   Done. Now the engineer double-clicks install.bat from their own account,
echo   without "Run as administrator".
echo   If the engineer's own account always runs elevated (UAC off), they run
echo   install.bat --user from a command window in this folder instead.
echo.
pause
endlocal
exit /b 0

:admin_fail
rem The administrator run writes no log, and its %%LOCALAPPDATA%% is IT's, not the engineer's.
echo.
echo   OpenStudio did not install. Send Mat Coalson a screenshot of this window.
echo.
pause
endlocal
exit /b 1

rem ---------------------------------------------------------------- helpers
:find_openstudio
rem Sets OSAPP to an OpenStudio Application 1.11 or newer folder in the usual places,
rem or leaves it undefined. The normal run checks it again with the full search.
set "OSAPP="
for %%R in ("%ProgramFiles%" "C:") do (
    for /f "delims=" %%D in ('dir /b /ad "%%~R\OpenStudioApplication-*" 2^>nul ^| findstr /r /i "^OpenStudioApplication-1\.1[1-9]\. ^OpenStudioApplication-1\.[2-9][0-9]\. ^OpenStudioApplication-[2-9]\."') do (
        if exist "%%~R\%%D\EnergyPlus\energyplus.exe" set "OSAPP=%%~R\%%D"
    )
)
goto :eof

:find_python
rem Sets PY to this user's own Python 3.12, or leaves it undefined. An all-users
rem Python is skipped on purpose: its packages would land in user site-packages,
rem which "python -I" (how the tools run) ignores.
set "PY="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
)
goto :eof

:done_fail
echo.
echo   Setup did not finish. Send %LOCALAPPDATA%\CEG\energy-audit-modeling-install.log
echo   to Mat Coalson, or a screenshot of this window.
echo.
pause
endlocal
exit /b 1
