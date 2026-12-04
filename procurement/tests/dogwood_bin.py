"""Find a usable dogwood binary. Other packages set DOGWOOD to a default path that may not exist."""

import os
import shutil


def find(*names: str) -> str | None:
    for candidate in [os.environ.get(n) for n in names] + [shutil.which("dogwood") if "DOGWOOD" in names else None]:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None
