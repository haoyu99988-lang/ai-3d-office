#!/usr/bin/env python3
"""Zero-token local file-event wakeup watcher for AI_Agent_Shared (Phoenix -> Antigravity)."""
import argparse
import sys
import time
from pathlib import Path


def snapshot(root: Path):
    state = {}
    for rel in ("tasks/inbox", "tasks/done", "results"):
        d = root / rel
        if not d.is_dir() or d.is_symlink():
            continue
        for p in d.iterdir():
            if p.name.startswith(".") or p.is_symlink() or not p.is_file():
                continue
            try:
                st = p.stat()
                state[f"{rel}/{p.name}"] = (st.st_mtime_ns, st.st_size)
            except OSError:
                continue
    return state


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shared-dir", default=str(Path.home() / "Downloads" / "AI_Agent_Shared"))
    ap.add_argument("--timeout", type=int, default=900, help="Max watch duration in seconds (default 900s = 15m)")
    ap.add_argument("--interval", type=float, default=1.0, help="Poll interval in seconds (default 1.0s)")
    ap.add_argument("--ignore-prefix", default="", help="Optional substring to ignore in newly changed paths")
    args = ap.parse_args()

    root = Path(args.shared_dir)
    base = snapshot(root)
    t0 = time.monotonic()
    while time.monotonic() - t0 < args.timeout:
        time.sleep(args.interval)
        cur = snapshot(root)
        changed = [
            k for k, v in cur.items()
            if base.get(k) != v and (not args.ignore_prefix or args.ignore_prefix not in k)
        ]
        if changed:
            print("WAKEUP_CHANGED:", ", ".join(sorted(changed)), flush=True)
            sys.exit(0)
    print(f"WAKEUP_TIMEOUT: no changes in {args.timeout}s", flush=True)
    sys.exit(0)


if __name__ == "__main__":
    main()
