@echo off
setlocal
set "txt=%~1"
if "%txt%"=="" goto EXIT
findstr . "%~1">hyfaust.txt
echo empty strings have been removed
echo the modified type is saved as hyfaust.txt  
pause>nul

:EXIT
exit /b