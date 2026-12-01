#!/usr/bin/env python3
"""Run CM1B installation verification from the project root."""

import sys

from cm1b_install import verify_installation

if __name__ == "__main__":
    raise SystemExit(verify_installation.run_cli())

sys.modules[__name__] = verify_installation
