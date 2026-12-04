"""Allows `python -m greffier`, including for detached recording processes."""

from __future__ import annotations

import sys
from pathlib import Path

from greffier.adapters.audio_windows import WORKER_SWITCH, run_worker


def main() -> None:
    if sys.argv[1:2] == [WORKER_SWITCH]:
        raise SystemExit(run_worker(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:]))
    from greffier.cli import application

    application()

if __name__ == "__main__":
    main()
