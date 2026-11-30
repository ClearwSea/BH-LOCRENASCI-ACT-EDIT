@echo off
pushd "%~dp0"
if exist ".venv-py313\Scripts\pythonw.exe" (
    start "" ".venv-py313\Scripts\pythonw.exe" save_editor.py
) else (
    python save_editor.py
    if errorlevel 1 pause
)
popd
