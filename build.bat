@echo off
rem Builds dist\F4BPatch.exe (UI) and dist\f4bpatch-cli.exe (command line).
rem Needs Python 3.9+ from python.org (tick "Add python.exe to PATH" and keep Tcl/Tk).
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller pytest || goto :fail
python -m pytest -q tests || goto :fail
python -m PyInstaller --noconfirm --clean --onefile --windowed --name F4BPatch --add-data "f4bpatch\hkx\recipe.json;f4bpatch\hkx" app_gui.py || goto :fail
python -m PyInstaller --noconfirm --clean --onefile --console --name f4bpatch-cli --add-data "f4bpatch\hkx\recipe.json;f4bpatch\hkx" app_cli.py || goto :fail
echo.
echo Done: dist\F4BPatch.exe and dist\f4bpatch-cli.exe
pause
exit /b 0
:fail
echo Build failed.
pause
exit /b 1
