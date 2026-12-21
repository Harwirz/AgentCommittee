"""Entry for the packaged Windows runtime."""

import sys

from committee.__main__ import run_cli

if __name__ == "__main__":
    # Redirected paths, hook events and replies use UTF-8 on every Windows locale.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    run_cli()
