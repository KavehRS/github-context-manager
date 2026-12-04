#!/usr/bin/env python3
"""Preflight deployment validation helper script."""

from __future__ import annotations

import sys

from github_context_manager.cli import main

if __name__ == "__main__":
    sys.exit(main(["validate-deployment", *sys.argv[1:]]))
