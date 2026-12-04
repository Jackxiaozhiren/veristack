"""Recreate the read-only `.sources/` snapshots from the pinned commits.

The upstream worktrees are never modified. This script only reads them with
`git archive` and extracts into `.sources/<name>`. Run it before
`scripts/measure_reduction.py` on a fresh checkout.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "SOURCES.lock"
TARGET_ROOT = ROOT / ".sources"


def extract(repo: str, commit: str, target: Path) -> int:
    if not Path(repo).is_dir():
        raise FileNotFoundError(f"source repository not found: {repo}")
    archive = subprocess.run(
        ["git", "-C", repo, "archive", commit],
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    if target.exists():
        if TARGET_ROOT not in target.parents:
            raise RuntimeError(f"refusing to remove a path outside .sources: {target}")
        shutil.rmtree(target)
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as bundle:
        bundle.extractall(target, filter="data")
    return len(archive)


def main() -> int:
    entries = json.loads(LOCK.read_text(encoding="utf-8"))
    if not TARGET_ROOT.exists():
        TARGET_ROOT.mkdir(parents=True)
    for name, entry in entries.items():
        target = TARGET_ROOT / name
        size = extract(str(entry["repo"]), str(entry["commit"]), target)
        files = sum(1 for path in target.rglob("*") if path.is_file())
        print(f"{name}: {entry['commit'][:12]} -> {target} ({files} files, {size / 1_048_576:.1f} MiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
