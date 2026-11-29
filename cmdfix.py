#!/usr/bin/env python3
"""CLI entry wrapper preserving direct execution and ~/.local/bin/cmdfix symlink."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cmdfix_pkg.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
