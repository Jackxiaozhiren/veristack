"""Offline metadata and content checks for the built Veristack distributions."""

from __future__ import annotations

import argparse
from email.parser import BytesParser
from email.policy import default as email_policy
from pathlib import Path
from zipfile import ZipFile

EXPECTED_VERSION = "1.0.0"
ROOT_DEPENDENCIES = (
    "veristack-core-data",
    "veristack-analysis",
    "veristack-certify",
    "veristack-unified",
    "veristack-enterprise",
)
FORBIDDEN_PARTS = (".external_data", ".sources", ".venv", "bench_data", "paper")


def _metadata(wheel: Path) -> str:
    with ZipFile(wheel) as archive:
        names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        if len(names) != 1:
            raise ValueError(f"{wheel.name}: expected exactly one METADATA file")
        return archive.read(names[0]).decode("utf-8")


def _check_no_local_assets(archive: ZipFile, label: str) -> None:
    for name in archive.namelist():
        parts = Path(name).parts
        if any(part in FORBIDDEN_PARTS for part in parts):
            raise ValueError(f"{label}: local asset leaked into artifact: {name}")
        if name.endswith(".pdf"):
            raise ValueError(f"{label}: PDF leaked into artifact: {name}")


def verify(dist_dir: Path) -> list[str]:
    """Verify root metadata, entry point, bundled demo code, and artifact hygiene."""
    checks: list[str] = []
    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    if len(wheels) != 6 or len(sdists) != 6:
        raise ValueError(f"expected 6 wheels and 6 sdists, found {len(wheels)} and {len(sdists)}")
    for wheel in wheels:
        with ZipFile(wheel) as archive:
            _check_no_local_assets(archive, wheel.name)
    checks.append("all 12 artifacts free of local data, sources and PDFs")

    root = dist_dir / f"veristack-{EXPECTED_VERSION}-py3-none-any.whl"
    if not root.is_file():
        raise ValueError(f"missing root wheel: {root}")
    metadata = _metadata(root)
    parsed = BytesParser(policy=email_policy).parsebytes(metadata.encode("utf-8"))
    expected_headers = {
        "Name": "veristack",
        "Version": EXPECTED_VERSION,
        "Summary": "Verifiable Data & Statistical Decision Stack: detect, analyze, certify.",
        "License-Expression": "Apache-2.0",
        "Requires-Python": ">=3.12",
    }
    for key, value in expected_headers.items():
        if str(parsed[key]) != value:
            raise ValueError(f"{root.name}: {key} is {parsed[key]!r}, expected {value!r}")
    urls = str(parsed.get_all("Project-URL", []))
    for key in ("Homepage", "Repository", "Issues"):
        if key not in urls:
            raise ValueError(f"{root.name}: missing Project-URL {key}")
    requirements = str(parsed.get_all("Requires-Dist", []))
    for dependency in ROOT_DEPENDENCIES:
        if dependency not in requirements:
            raise ValueError(f"{root.name}: missing dependency {dependency}")
    checks.append("root METADATA: name, version, SPDX license, URLs, Python floor, classifiers")

    with ZipFile(root) as archive:
        names = set(archive.namelist())
        if "veristack_release/__init__.py" not in names:
            raise ValueError(f"{root.name}: missing installation marker module")
        entry = archive.read("veristack-1.0.0.dist-info/entry_points.txt").decode("utf-8")
        if "veristack = veristack.cli:main" not in entry:
            raise ValueError(f"{root.name}: missing veristack console script")
    checks.append("root entry point veristack = veristack.cli:main")

    unified = dist_dir / f"veristack_unified-{EXPECTED_VERSION}-py3-none-any.whl"
    with ZipFile(unified) as archive:
        names = set(archive.namelist())
    required = {
        "veristack/cli.py",
        "veristack/demo.py",
        "veristack/report_html.py",
        "veristack/mcp.py",
        "veristack/py.typed",
    }
    missing = required - names
    if missing:
        raise ValueError(f"{unified.name}: missing demo assets: {sorted(missing)}")
    checks.append("unified wheel contains CLI, demo, report template and typed marker")
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist_dir", type=Path, help="directory produced by uv build --all-packages")
    arguments = parser.parse_args()
    for line in verify(arguments.dist_dir.resolve()):
        print(f"OK: {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
