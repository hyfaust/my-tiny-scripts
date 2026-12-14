:: function  backup the savedata, default user2.dat
:: usgae  just click and run
:: PS  dat2 is orginal savedat's backup
@echo off
cd /d "%appdata%\..\LocalLow\Team Cherry\Hollow Knight"
echo confirm that you want to override the savedata using backup
pause>nul
copy /Y user2.dat .\user2.dat2
copy /Y user2.dat1 .\user2.dat
choice /c qr /m " [q]uit or [r]estart, press the button: "
if errorlevel 2 (
    taskkill /f /im hollow_knight.exe /T
    start steam://rungameid/367520
    exit /b
) else if errorlevel 1 (
    exit /b
) 
