#!/usr/bin/env python3
"""Run the CM1B command-line installer from the project root."""

import sys

from cm1b_install import setup_cli

if __name__ == "__main__":
    raise SystemExit(setup_cli.run_cli())

sys.modules[__name__] = setup_cli
