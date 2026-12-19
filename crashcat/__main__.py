"""Entry point for running `python3 -m crashcat`."""

import sys

from crashcat.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
    