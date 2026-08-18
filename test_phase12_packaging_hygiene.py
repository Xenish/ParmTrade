from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest


BANNED_DIR_NAMES = {".venv", "__pycache__", ".pytest_cache", "__MACOSX", "historical_series_cache"}
BANNED_FILE_NAMES = {".DS_Store"}
BANNED_SUFFIXES = {".pyc"}

ALLOWED_NEW_PATHS = {
    "post_entry_research/research_readiness.py",
    "test_phase12_research_readiness.py",
    "test_phase12_packaging_hygiene.py",
    "PHASE_12_RESEARCH_READINESS_CONTRACT.md",
    "PHASE_12_ENGINEERING_COMPLETION_HANDOFF.md",
    "TEST_REPORT_PHASE_12_RESEARCH_READINESS.txt",
}


def _banned(name: str) -> bool:
    item = Path(name)
    return bool(set(item.parts) & BANNED_DIR_NAMES) or item.name in BANNED_FILE_NAMES or item.suffix in BANNED_SUFFIXES


def tree_violations(root: Path) -> list[str]:
    return sorted({
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if _banned(path.relative_to(root).as_posix())
    })


def zip_violations(path: Path) -> list[str]:
    violations: list[str] = []
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        counts: dict[str, int] = {}
        for name in names:
            counts[name] = counts.get(name, 0) + 1
            if _banned(name):
                violations.append(name)
        violations.extend(f"DUPLICATE:{name}" for name, count in counts.items() if count > 1)
    return sorted(set(violations))


def path_drift(*, baseline_zip: Path, current_root: Path) -> tuple[list[str], list[str]]:
    with zipfile.ZipFile(baseline_zip) as archive:
        baseline = {
            name.rstrip("/") for name in archive.namelist()
            if name and not name.endswith("/") and not _banned(name)
        }
    current = {
        path.relative_to(current_root).as_posix()
        for path in current_root.rglob("*")
        if path.is_file() and not _banned(path.relative_to(current_root).as_posix())
    }
    return sorted(baseline - current), sorted(current - baseline - ALLOWED_NEW_PATHS)


def test_detector_rejects_banned_and_duplicate_members(tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("a.py", "1")
        archive.writestr("a.py", "2")
        archive.writestr("__pycache__/a.pyc", "x")
    assert "DUPLICATE:a.py" in zip_violations(bad)
    assert "__pycache__/a.pyc" in zip_violations(bad)


def test_existing_opaque_hash_u_paths_are_never_renamed(tmp_path):
    baseline = tmp_path / "baseline.zip"
    with zipfile.ZipFile(baseline, "w") as archive:
        archive.writestr("#U00E7-source.txt", "x")
    root = tmp_path / "root"; root.mkdir()
    (root / "#U00E7-source.txt").write_text("x", encoding="utf-8")
    missing, extra = path_drift(baseline_zip=baseline, current_root=root)
    assert missing == []
    assert extra == []


def test_release_tree_hygiene_when_supplied():
    value = os.environ.get("PHASE12_RELEASE_ROOT")
    if not value:
        pytest.skip("Phase12 release root only supplied during acceptance")
    assert tree_violations(Path(value)) == []


def test_no_new_unrelated_path_drift_when_supplied():
    root = os.environ.get("PHASE12_RELEASE_ROOT")
    baseline = os.environ.get("PHASE12_BASELINE_ZIP")
    if not root or not baseline:
        pytest.skip("Phase12 baseline/root only supplied during acceptance")
    missing, extra = path_drift(baseline_zip=Path(baseline), current_root=Path(root))
    assert missing == []
    assert extra == []


def test_delivery_zip_hygiene_when_supplied():
    value = os.environ.get("PHASE12_DELIVERY_ZIP")
    if not value:
        pytest.skip("Phase12 delivery ZIP only supplied after packaging")
    assert zip_violations(Path(value)) == []
