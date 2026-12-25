"""Keep the desktop launcher available to CM1B.cmd and existing scripts."""

import os
from pathlib import Path
import sys

# When CM1B.exe hosts python3*.dll in-process on Windows, preserve sys.executable
# pointing to the bundled runtime/python.exe so MCP servers and scheduled tasks
# continue invoking the Python CLI interpreter directly.
_runtime_python = os.environ.pop("CM1B_PYTHON_EXECUTABLE", None)
if _runtime_python:
    try:
        _candidate = Path(_runtime_python).resolve(strict=True)
        if _candidate.is_file() and _candidate.parent == Path(sys.prefix).resolve():
            sys.executable = sys._base_executable = str(_candidate)
    except OSError:
        pass

from cm1b_install.desktop import app

if __name__ == "__main__":
    raise SystemExit(app.main())

sys.modules[__name__] = app
