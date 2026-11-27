@echo off
setlocal
set "DRIVESCOPE_BIN=%~dp0DriveScope.bin"
set "DRIVESCOPE_MODE="
if /i "%~1"=="--snapshot" set "DRIVESCOPE_MODE=--snapshot"
powershell.exe -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $s=New-Object Diagnostics.ProcessStartInfo; $s.FileName=$env:DRIVESCOPE_BIN; $s.UseShellExecute=$false; $s.Arguments=$env:DRIVESCOPE_MODE; if ($s.Arguments) { $out=[IO.Path]::GetTempFileName(); $s.EnvironmentVariables['DRIVESCOPE_SNAPSHOT']=$out }; try { $p=[Diagnostics.Process]::Start($s); $p.WaitForExit(); if ($out -and $p.ExitCode -eq 0) { [IO.File]::ReadAllText($out) }; exit $p.ExitCode } finally { if ($out) { [IO.File]::Delete($out) } }"
exit /b %errorlevel%
