"""Keep the desktop launcher available to CM1B.cmd and existing scripts."""

import sys

from cm1b_install.desktop import app

if __name__ == "__main__":
    raise SystemExit(app.main())

sys.modules[__name__] = app
