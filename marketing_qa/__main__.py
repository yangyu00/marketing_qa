"""入口：python -m marketing_qa [--once DATE] [--spec N] [--cleanup-only] [--check]"""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
