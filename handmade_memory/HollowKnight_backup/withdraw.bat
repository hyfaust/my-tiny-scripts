:: function  use dat2 to withdraw the former operation (backup,return)
:: usgae  just click and run
:: PS  only change the savedata, backups are not modified
@echo off
echo confirm that you want use you former backup or savedata
pause>nul
cd /d "%appdata%\..\LocalLow\Team Cherry\Hollow Knight"
copy /Y user2.dat2 .\user2.dat
exit /b
