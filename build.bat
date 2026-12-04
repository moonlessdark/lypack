@echo off
cd /d "%~dp0"

python -m PyInstaller --noconfirm --clean LYPackTool.spec
if errorlevel 1 goto fail

echo.
echo Build complete: dist\LYPackTool-win64\
echo Distribute the whole folder, not just the EXE.
goto :eof

:fail
echo.
echo Build failed. Check the PyInstaller output above.
exit /b 1
