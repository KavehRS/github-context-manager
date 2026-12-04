"""Module entrypoint for `python -m github_context_manager`."""

from __future__ import annotations

import sys

from github_context_manager.cli import main

if __name__ == "__main__":
    sys.exit(main())
