@echo off

pushd "%~dp0"

set "PYEXE=.venv-py313\Scripts\python.exe"
if not exist "%PYEXE%" set "PYEXE=.build-env\Scripts\python.exe"

"%PYEXE%" -m PyInstaller --noconfirm --onefile --windowed --name BH3-V1.9-Save-Editor-v0.8.5 --add-data "%~dp0stage_catalog.json;." --add-data "%~dp0costume_catalog.json;." --add-data "%~dp0editor_catalog.json;." --add-data "%~dp0recommended_loadouts.json;." --add-data "%~dp0ui;ui" --hidden-import webview_ui --distpath dist --workpath build --specpath build save_editor.py

if errorlevel 1 pause

popd
