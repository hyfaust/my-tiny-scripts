@echo off
setlocal
set "PS=pwsh"
where pwsh >nul 2>nul || set "PS=powershell"
%PS% -NoProfile -Command "Get-ChildItem | Get-Random | ForEach-Object { Start-Process -FilePath $_.FullName }"