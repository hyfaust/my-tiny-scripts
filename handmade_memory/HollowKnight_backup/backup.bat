:: function  backup the savedata, default user2.dat
:: usgae  just click and run
:: PS  dat2 is the original backup's backup
@echo off
cd /d "%appdata%\..\LocalLow\Team Cherry\Hollow Knight"
fc /b user2.dat user2.dat1 >nul
if %errorlevel% equ 0 (
echo you already have a same backup
echo press any button to exit
pause>nul
exit /b
)
if exist "user2.dat2" (
copy /Y user2.dat1 .\user2.dat2 
copy /Y user2.dat .\user2.dat1
echo backup complete!
) else (
echo first use, create two backup files
fsutil file createnew user2.dat2 0
copy /Y user2.dat .\user2.dat1
echo initialization and backup complete!
)
echo press any button to exit
pause>nul





