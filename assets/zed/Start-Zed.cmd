@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "ERRORLEVEL="
set "PATH=%SystemRoot%\System32;%PATH%"
set "zedRoot=%~dp0"
pushd "%zedRoot%" || exit /b 1
echo Zed Portable: debian13-agent /home/agent
"%zedRoot%bin\zed.exe" --user-data-dir "%zedRoot%data" --wsl debian13-agent /home/agent
set "result=%ERRORLEVEL%"
popd
exit /b %result%
