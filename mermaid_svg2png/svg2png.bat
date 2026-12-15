@echo off
chcp 65001 >nul
python "%~dp0svg2png.py" %*
