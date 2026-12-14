@echo off
echo please confirm the operation
echo.
pause>nul 
for /d %%i in (*) do (
echo directory: %%i
cd %%i 
	for /d %%n in (*) do (
	move "%%n\*" ".\" 
	rd "%%n"  
	echo.	)
cd %~dp0  
rem 回到当前目录
)
echo Complete, press any button to exit
pause>nul 