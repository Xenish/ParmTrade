from __future__ import annotations

import zipfile
from pathlib import Path


BANNED_DIR_NAMES = {".venv", "__pycache__", ".pytest_cache", "__MACOSX", "historical_series_cache"}
BANNED_FILE_NAMES = {".DS_Store"}
BANNED_SUFFIXES = {".pyc"}


def tree_hygiene_violations(root: Path) -> list[str]:
    violations: list[str] = []
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        parts = set(path.relative_to(root).parts)
        if parts & BANNED_DIR_NAMES:
            violations.append(rel)
            continue
        if path.name in BANNED_FILE_NAMES or path.suffix in BANNED_SUFFIXES:
            violations.append(rel)
    return sorted(set(violations))


def zip_hygiene_violations(path: Path) -> list[str]:
    violations: list[str] = []
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        duplicates = sorted({name for name in names if names.count(name) > 1})
        violations.extend(f"DUPLICATE:{name}" for name in duplicates)
        for name in names:
            parts = set(Path(name).parts)
            if parts & BANNED_DIR_NAMES:
                violations.append(name)
                continue
            item = Path(name)
            if item.name in BANNED_FILE_NAMES or item.suffix in BANNED_SUFFIXES:
                violations.append(name)
    return sorted(set(violations))


def unrelated_path_drift(
    *, baseline_zip: Path, current_root: Path, allowed_new_paths: set[str]
) -> tuple[list[str], list[str]]:
    with zipfile.ZipFile(baseline_zip) as archive:
        baseline = {
            name.rstrip("/") for name in archive.namelist()
            if name and not name.endswith("/") and not _is_banned_member(name)
        }
    current = {
        path.relative_to(current_root).as_posix()
        for path in current_root.rglob("*") if path.is_file() and not _is_banned_member(path.relative_to(current_root).as_posix())
    }
    missing_existing = sorted(baseline - current)
    unexpected_new = sorted(current - baseline - allowed_new_paths)
    return missing_existing, unexpected_new


def _is_banned_member(name: str) -> bool:
    item = Path(name)
    if set(item.parts) & BANNED_DIR_NAMES:
        return True
    return item.name in BANNED_FILE_NAMES or item.suffix in BANNED_SUFFIXES


def test_hygiene_detector_rejects_banned_members_and_duplicates(tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("src/a.py", "x")
        archive.writestr("src/__pycache__/a.pyc", "x")
        archive.writestr("src/a.py", "y")
    violations = zip_hygiene_violations(bad)
    assert "src/__pycache__/a.pyc" in violations
    assert "DUPLICATE:src/a.py" in violations


def test_existing_hash_u_paths_are_not_renamed_by_hygiene_logic(tmp_path):
    baseline = tmp_path / "baseline.zip"
    with zipfile.ZipFile(baseline, "w") as archive:
        archive.writestr("#U00E7-source.txt", "canonical opaque name")
        archive.writestr("main.py", "x")
    current = tmp_path / "current"
    current.mkdir()
    (current / "#U00E7-source.txt").write_text("canonical opaque name", encoding="utf-8")
    (current / "main.py").write_text("x", encoding="utf-8")
    missing, extra = unrelated_path_drift(baseline_zip=baseline, current_root=current, allowed_new_paths=set())
    assert missing == []
    assert extra == []


def test_release_tree_hygiene_acceptance_when_target_supplied():
    import os
    import pytest
    value = os.environ.get("PHASE11_RELEASE_ROOT")
    if not value:
        pytest.skip("release root supplied only in packaging acceptance run")
    root = Path(value)
    assert tree_hygiene_violations(root) == []


def test_no_new_unrelated_path_drift_when_baseline_supplied():
    import os
    import pytest
    root_value = os.environ.get("PHASE11_RELEASE_ROOT")
    baseline_value = os.environ.get("PHASE11_BASELINE_ZIP")
    if not root_value or not baseline_value:
        pytest.skip("release root/baseline supplied only in packaging acceptance run")
    allowed_new = {
        "post_entry_research/quality_attestation.py",
        "test_phase11_quality_attestation.py",
        "test_release_packaging_hygiene.py",
        "PHASE_11_QUALITY_MISSINGNESS_CONTRACT.md",
        "PHASE_11_ENGINEERING_COMPLETION_HANDOFF.md",
        "TEST_REPORT_PHASE_11_QUALITY_MISSINGNESS.txt",
        "PHASE_11_FIX_COMPLETION_HANDOFF.md",
    }
    missing, extra = unrelated_path_drift(
        baseline_zip=Path(baseline_value), current_root=Path(root_value), allowed_new_paths=allowed_new,
    )
    assert missing == []
    assert extra == []


def test_delivery_zip_hygiene_when_target_supplied():
    import os
    import pytest
    value = os.environ.get("PHASE11_DELIVERY_ZIP")
    if not value:
        pytest.skip("delivery ZIP supplied only after package creation")
    assert zip_hygiene_violations(Path(value)) == []
