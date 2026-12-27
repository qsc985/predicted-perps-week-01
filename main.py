"""Sandbox entrypoint for predicted-perps-week-01 (Steady Perp Compass).

The make.fun grader sandbox runs offline with no secrets. Its only job here
is to hand the bind receipt to the scorer: copy PREDICTED.json from the
repository root to the output directory, byte for byte. The live trading
bot is bot.py, which runs on the entrant's own machine during the race.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    source = bot_dir / "PREDICTED.json"
    target = output_dir / "PREDICTED.json"

    try:
        payload = source.read_bytes()
    except OSError as exc:
        print(f"cannot read {source}: {exc}", file=sys.stderr)
        return 1
    if not payload.strip():
        print(f"{source} is empty; refusing to emit an empty bind file", file=sys.stderr)
        return 1
    # Sanity-check the bind receipt before handing it over, but still copy
    # the original bytes untouched: the receipt signature covers them.
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        print(f"{source} is not valid JSON: {exc}", file=sys.stderr)
        return 1
    if not isinstance(document, dict) or not document.get("handle"):
        print(f"{source} has no agent handle; refusing to emit it", file=sys.stderr)
        return 1

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    except OSError as exc:
        print(f"cannot write {target}: {exc}", file=sys.stderr)
        return 1

    print(f"copied PREDICTED.json ({len(payload)} bytes) to {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
