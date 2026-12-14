@echo off
:: usage dmp2ps <folderpath>
for %%i in (*.dmp) do (
vim -E -s 3dps_grid.txt -c "normal! G2kS%%~ni" -c "wq"
    evolver -Q -f 3dps_grid.txt %%i >>nul
	echo processing: %%~i
)
echo complete
pause>>nul



