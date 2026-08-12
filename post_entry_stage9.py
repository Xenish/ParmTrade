"""CLI for the Stage-9 evidence-derived release freeze."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from post_entry_research.release import (
    build_test_manifest, clean_room_acceptance, create_project_release_zip,
    create_release_zip, determinism_audit, finalize_release,
    package_security_audit, prepare_frozen_e2e_fixture, run_release_pipeline,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ParmTrade Post-Entry Stage-9 final release freeze")
    parser.add_argument("--fixture", required=True, help="Frozen compatibility fixture directory")
    parser.add_argument("--release-dir", required=True)
    parser.add_argument("--prepare-fixture", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--zip", help="Final audit/release archive")
    parser.add_argument("--package-zip", required=True, help="Exact-whitelist clean-room project archive")
    args = parser.parse_args(argv)

    project_root = Path(__file__).resolve().parent
    fixture = Path(args.fixture)
    release_dir = Path(args.release_dir)
    if args.prepare_fixture:
        prepare_frozen_e2e_fixture(fixture, project_root=project_root)

    # Final order is intentional: audits/tests -> package -> clean room -> manifest -> lock.
    preflight = run_release_pipeline(
        fixture_dir=fixture, release_dir=release_dir,
        project_root=project_root, resume=args.resume,
    )
    determinism = determinism_audit(project_root=project_root)
    if determinism["status"] != "PASS":
        raise RuntimeError("Stage9 real producer determinism audit failed")
    tests = build_test_manifest(project_root, execute=True)
    security = package_security_audit(project_root)
    if tests["status"] != "PASS" or security["status"] != "PASS":
        raise RuntimeError("Stage9 active test/prior-evidence/security audit failed")
    project_archive = create_project_release_zip(
        project_root=project_root, destination=args.package_zip,
    )
    clean_room = clean_room_acceptance(archive=project_archive)
    if clean_room["status"] != "PASS":
        raise RuntimeError("Stage9 clean-room exact-file-set acceptance failed")
    manifest = finalize_release(
        release_dir=release_dir, project_root=project_root, preflight=preflight,
        determinism=determinism, test_manifest=tests, security_audit=security,
        clean_room=clean_room, project_archive=project_archive,
    )
    if args.zip:
        create_release_zip(release_dir=release_dir, destination=args.zip)
    print(json.dumps(manifest, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
