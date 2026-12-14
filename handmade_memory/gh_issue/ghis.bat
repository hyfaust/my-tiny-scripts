@echo off
setlocal

:: Check if filepath is provided
if "%~1"=="" (
    echo Error: filepath argument is required.
    exit /b 1
)

set filepath=%~1
set label=%~2

:: Set default label if not provided
if "%label%"=="" set label=Casual

:: Extract filename without extension
for %%F in ("%filepath%") do set "filename=%%~nF"

:: Confirm with user before proceedings
echo Title will be: %filename%
echo Body file: %filepath%
echo Label: %label%
echo Press any key to confirm, or Ctrl+C to cancel.
pause >nul

:: Create the GitHub issue
pushd .
cd /d %blog%
gh issue create --title "%filename%" --body-file "%filepath%" --label "%label%"
popd