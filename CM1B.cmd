@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "UV_PROJECT_ENVIRONMENT=%~dp0.venv"
where uv >nul 2>&1 || goto missing_uv
uv sync --locked --inexact || goto failed
uv run --no-sync python -B -c "import tkinter as tk; root = tk.Tk(); root.withdraw(); root.destroy()" || goto failed
start "" "%UV_PROJECT_ENVIRONMENT%\Scripts\pythonw.exe" -B "%~dp0try_setup.py" %*
if errorlevel 1 goto failed
popd
exit /b 0

:missing_uv
echo Install uv from https://docs.astral.sh/uv/ and open CM1B.cmd again.
goto stop

:failed
echo CM1B could not start. Check the output above and confirm Python has Tk support.

:stop
pause
popd
exit /b 1
