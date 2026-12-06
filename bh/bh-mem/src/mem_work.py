#!/usr/bin/env python3
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


SCRIPT_DIR = Path(__file__).resolve().parent
MEM_PATH = SCRIPT_DIR / "mem.py"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ.copy()
    env.setdefault("SKILL_PGDATABASE", "Work-memory")
    env.setdefault("PGDATABASE", "Work-memory")
    env.setdefault("PGHOST", "localhost")
    env.setdefault("PGPORT", "5432")
    result = subprocess.run([sys.executable, str(MEM_PATH), *args], env=env, check=False)
    return int(result.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
