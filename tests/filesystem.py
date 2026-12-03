"""Temporary filesystem fixtures used by tests that write to disk."""

from pathlib import Path
import tempfile
import time


class TemporaryDirectory(tempfile.TemporaryDirectory):
    def cleanup(self):
        root = Path(self.name)
        deadline = None
        while True:
            try:
                super().cleanup()
                return
            except OSError as error:
                failed = Path(error.filename or "")
                if getattr(error, "winerror", None) != 145 or not failed.is_relative_to(root):
                    raise
                if deadline is None:
                    deadline = time.monotonic() + 0.25

                # Windows can keep unlinked directory entries pending until their last
                # handle closes. Retry only rmdir so a newly written file still fails.
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise error
                    time.sleep(min(0.01, remaining))
                    try:
                        failed.rmdir()
                    except OSError as retry:
                        if getattr(retry, "winerror", None) != 145:
                            raise
                    else:
                        break
