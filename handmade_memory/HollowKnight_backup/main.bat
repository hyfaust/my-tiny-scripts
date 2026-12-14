@echo off
:restart
cd /d "%~dp0"
choice /c brw /m " backup,return or withdraw: "
if errorlevel 3 (
    call withdraw.bat
	) else if errorlevel 2 (
	call return.bat
	) else if errorlevel 1 (
	call backup.bat
	)
echo accomplished!!!
echo -----------q: quit the main program--------------------------
echo -----------r: return to the main choice----------------------
choice /c qr /n
if errorlevel 2 (
    goto restart
	) else if errorlevel 1 (
	exit /b
	)