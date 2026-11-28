"""Entry point Chrome execs (via host_entry.cmd).

Runs the native messaging loop in host.py. Keeping this separate means
the manifest path points at a stable wrapper and host.py stays fully
importable for tests.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import host  # noqa: E402

if __name__ == "__main__":
    sys.exit(host.main())
