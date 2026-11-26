#!/usr/bin/env python3
"""Package a prepared case directory for the local HIS review upload button."""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

from core import CASE_RE, read_json


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, help="prepared patients/case-ID directory")
    parser.add_argument("--output", required=True, help="destination .zip (must not exist)")
    args = parser.parse_args()
    case = Path(args.case).resolve()
    output = Path(args.output).resolve()
    if not CASE_RE.fullmatch(case.name):
        raise ValueError("Case directory must be named case-ID")
    if output.suffix.lower() != ".zip" or output.exists() or case in output.parents:
        raise ValueError("Choose a new .zip output path outside the case directory")
    required = ("his_candidate.json", "his_review_queue.json", "his_emr_document_candidates.json", "evidence_pages.json")
    if any(not (case / name).is_file() for name in required):
        raise ValueError("Case is missing a prepared HIS review package")
    if read_json(case / "his_candidate.json").get("case_id") != case.name:
        raise ValueError("Case ID mismatch")
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(case.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Symlink cannot be packaged: {path}")
            if not path.is_file() or path.name in {".DS_Store"} or "__pycache__" in path.parts:
                continue
            archive.write(path, arcname=f"{case.name}/{path.relative_to(case).as_posix()}")
    output.chmod(0o600)
    print(f"Created {output} ({output.stat().st_size} bytes). Contains sensitive clinical data.")


if __name__ == "__main__":
    main()
