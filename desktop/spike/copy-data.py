#!/usr/bin/env python3
"""Copy the live FlipTrack data and config into a throwaway dev copy. Never prints secrets."""
import argparse
import os
import shutil
import sqlite3
import sys
from pathlib import Path

DB = "flipdesk.db"
SKIP = {DB, DB + "-wal", DB + "-shm", DB + "-journal"}


def counts(conn):
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}


def copy_tree(src, dst):
    shutil.copytree(src, dst, ignore=lambda d, names: [n for n in names if Path(d) == src and n in SKIP])


def main():
    share = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", type=Path, default=Path("/home/box/Projects/fliptrack"))
    ap.add_argument("--dest", type=Path, default=share / "fliptrack-dev")
    ap.add_argument("--force", action="store_true", help="replace an existing copy")
    args = ap.parse_args()

    src_data, src_config = args.source / "data", args.source / "config"
    data, config = args.dest / "data", args.dest / "config"
    if not (src_data / DB).is_file():
        sys.exit(f"no database at {src_data / DB}")
    if data.exists() or config.exists():
        if not args.force:
            sys.exit(f"a copy already exists under {args.dest}; use --force to replace it")
        for d in (data, config):
            if d.exists():
                shutil.rmtree(d)

    os.umask(0o077)
    args.dest.mkdir(parents=True, exist_ok=True)
    copy_tree(src_data, data)
    copy_tree(src_config, config)
    if (config / "secret.key").exists():
        (config / "secret.key").chmod(0o600)

    src = sqlite3.connect((src_data / DB).resolve().as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(data / DB)
    try:
        # The live app may write while we copy: retry until both sides agree.
        for _ in range(3):
            src.backup(dst)
            want, got = counts(src), counts(dst)
            if want == got:
                break
        check = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        src.close()
        dst.close()

    print(f"{'table':<24}{'source':>8}{'copy':>8}")
    for t in sorted(want.keys() | got.keys()):
        print(f"{t:<24}{want.get(t, '-'):>8}{got.get(t, '-'):>8}")
    if want != got or check != "ok":
        sys.exit(f"copy does not match the source (integrity: {check})")
    print(f"copied to {args.dest} (integrity ok)")


if __name__ == "__main__":
    main()
