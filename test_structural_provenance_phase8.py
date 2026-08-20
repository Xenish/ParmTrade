import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import post_entry_research.structural_provenance as sp
from artifact_catalog import SEALABLE_JSONL_PATHS, _logical_group, logical_artifact_sha256
from genesis import (
    GENESIS_REQUIRED_FEATURES,
    GENESIS_V1_SEMANTIC_MANIFEST,
    GENESIS_V1_SPEC_HASH,
    classify_genesis,
    compute_genesis_spec_hash,
)
from post_entry_research.market_structure_snapshot import (
    MARKET_STRUCTURE_PROJECTION_VERSION,
    MARKET_STRUCTURE_SUMMARY_VERSION,
)
from post_entry_research.target_aware_structure import (
    TARGET_AWARE_STRUCTURE_VERSION,
    build_target_aware_structure,
)


T0 = 1_800_000_000_000
M15 = 15 * 60_000


def _jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in rows), encoding="utf-8")


def _target(tag: str, count2: int, count3: int):
    def p(pct, count):
        return {
            "targetPct": float(pct),
            "targetPrice": 100.0 * (1 + pct / 100.0),
            "resistance": {"15m": [], "1h": []},
            "bearishFvg": [],
            "bearishLiquidityVoid": [],
            "rawObstructionCount": count,
            "firstOpposingLevel": None,
            "fixtureTag": tag,
        }
    return {
        "version": TARGET_AWARE_STRUCTURE_VERSION,
        "targets": {"2pct": p(2, count2), "3pct": p(3, count3)},
    }


def _causal_target_aware_shadow(*, source_time_ms=T0):
    fvg = {
        "imbalanceId": "F-CAUSAL",
        "direction": "BEARISH",
        "lower": 100.4,
        "upper": 101.4,
        "remainingLower": 100.8,
        "remainingUpper": 101.3,
        "widthPct": 0.99,
        "widthAtr": 1.0,
        "lifecycleStatus": "ACTIVE",
        "relevanceStatus": "ACTIONABLE",
        "originCleanliness": "CLEAN",
        "originPriorOverlapPct": 0.0,
        "availableAtMs": source_time_ms,
    }
    empty_sr = {"zones": [], "semantic": {"directionalResistances": []}}
    tf15 = {
        "referenceAtr": 1.0,
        "supportResistance": copy.deepcopy(empty_sr),
        "imbalance": {
            "all": [fvg],
            "actionableFvgs": ["F-CAUSAL"],
            "liquidityVoids": ["F-CAUSAL"],
        },
    }
    tf1h = {
        "referenceAtr": 2.0,
        "supportResistance": copy.deepcopy(empty_sr),
        "imbalance": {"all": [], "actionableFvgs": [], "liquidityVoids": []},
    }
    return {
        "marketStructureStatus": "AVAILABLE",
        "marketStructureQualityReasons": [],
        "marketStructureError": None,
        "marketStructure": {
            "analysisTimeMs": T0,
            "integrationProjection": {"historyCoverageThroughMs": T0},
            "timeframes": {"15m": tf15, "1h": tf1h},
        },
    }


def _summary(status: str, tag: str):
    quality_reasons = [] if status == "AVAILABLE" else [f"SRC_{status}"]
    def tf(timeframe):
        return {
            "nearestActiveSupport": {"zoneId": f"{tag}-{timeframe}-AS", "distancePct": 0.4},
            "nearestActiveResistance": {"zoneId": f"{tag}-{timeframe}-AR", "distancePct": 0.7},
            "nearestDirectionalSupport": {"zoneId": f"{tag}-{timeframe}-DS", "distancePct": 0.5, "validatedAtMs": T0},
            "nearestDirectionalResistance": {"zoneId": f"{tag}-{timeframe}-DR", "distancePct": 0.8, "validatedAtMs": T0},
            "decisionSupportIds": [f"{tag}-{timeframe}-DS"],
            "decisionResistanceIds": [f"{tag}-{timeframe}-DR"],
        }
    return {
        "summaryVersion": MARKET_STRUCTURE_SUMMARY_VERSION,
        "status": status,
        "qualityReasons": quality_reasons,
        "semantic": {"15m": tf("15m"), "1h": tf("1h")},
    }


def _raw(ref: str, config_hash: str):
    return {
        "marketStructureRef": ref,
        "engineVersion": sp.MARKET_STRUCTURE_ENGINE_VERSION,
        "schemaVersion": sp.MARKET_STRUCTURE_SCHEMA_VERSION,
        "configHash": config_hash,
        "data": {"projectionVersion": MARKET_STRUCTURE_PROJECTION_VERSION, "configHash": config_hash},
    }


def _research(tag: str, status: str):
    return {
        "marketStructureResearchVersion": sp.MARKET_STRUCTURE_RESEARCH_VERSION,
        "status": status,
        "metadata": {"semanticManifestHash": sp.MARKET_STRUCTURE_RESEARCH_SEMANTIC_MANIFEST_HASH},
        "roleLifecycleContext": {
            "nearestGeometricSupport": {
                "zoneId": f"{tag}-LEGACY-S",
                "roleLifecycleClass": "ESTABLISHED_CURRENT_ROLE",
            },
            "nearestGeometricResistance": {"zoneId": f"{tag}-LEGACY-R"},
        },
    }


def _stage4(snapshot_id: str, at: int, status: str, target, ref: str, tag: str):
    return {
        "pathSnapshotId": snapshot_id,
        "lifecycleId": "L1",
        "symbol": "AAAUSDT",
        "sourceDirection": "LONG",
        "entryTimeMs": T0,
        "entryPrice": 100.0,
        "analysisTimeMs": at,
        "isEntrySnapshot": at == T0,
        "features": ({
            **({"targetAwareStructure": copy.deepcopy(target)} if target is not None else {}),
            "marketStructureResearch": _research(tag, status),
        }),
        "marketStructureSummary": _summary(status, tag),
        "marketStructureRef": ref,
    }


def _genesis_source():
    features = {
        "candidateReturn1h": 3.1,
        "rvolDelta30m": 0.4,
        "oiDelta30m": 0.2,
        "takerBuyShareDelta30m": 0.3,
        "recent30Return": 3.2,
        "prior30Return": 1.5,
        "nonOverlapping30mAccelerationPctPoints": 1.7,
        "recoveryFromRecentLowPct": 2.0,
        "marketMedianRvol15m": 1.3,
    }
    row = dict(features)
    row.update(classify_genesis(features))
    row.update({
        "variantLifecycleId": "L1",
        "signalTimeMs": T0,
        "featureCutoffTimeMs": T0,
        "decisionTimeMs": T0,
    })
    return row


class Phase8StructuralProvenanceTest(unittest.TestCase):
    def _fixture(self, *, genesis_enabled=True, late_status="PARTIAL"):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        (root / "run_metadata.json").write_text(json.dumps({"datasetId": "D1"}), encoding="utf-8")
        mc = root / "research_market_context"
        mc.mkdir(parents=True)
        (mc / "manifest.json").write_text(json.dumps({
            "preEntryBindingEnabled": genesis_enabled,
            "preEntryContextVersion": "1.1" if genesis_enabled else None,
        }), encoding="utf-8")
        if genesis_enabled:
            _jsonl(mc / "candidate_context_features.jsonl", [_genesis_source()])

        _jsonl(root / "role_policy_observations.jsonl", [{
            "rolePolicyObservationSchemaVersion": sp.ROLE_POLICY_OBSERVATION_SCHEMA_VERSION,
            "marketEpisodeId": "L1",
            "timeMs": T0,
            "candidateObservationId": "ROLE-OBS-1",
            "selectedSupportId": "SUP-T0",
            "selectedTimeframe": "15m",
            "selectedDistancePct": 0.6,
            "selectedSignedDistancePct": 0.6,
            "selectedInsideZone": False,
            "candidateCount": 2,
            "selectorOutcome": "SELECTED",
            "geometricSupportSelectorVersion": sp.GEOMETRIC_SUPPORT_SELECTOR_VERSION,
            "geometricSupportSelectorSemanticManifestHash": sp.GEOMETRIC_SUPPORT_SELECTOR_SEMANTIC_MANIFEST_HASH,
            "roleLifecycleStage": "ESTABLISHED_CURRENT_ROLE",
            "roleLifecycleKernelVersion": sp.ROLE_LIFECYCLE_KERNEL_VERSION,
            "roleLifecycleKernelSemanticManifestHash": sp.ROLE_LIFECYCLE_KERNEL_SEMANTIC_MANIFEST_HASH,
            "policyVersion": sp.ROLE_POLICY_VERSION,
            "rolePolicyVersion": sp.ROLE_POLICY_VERSION,
            "rolePolicySemanticManifestHash": sp.ROLE_POLICY_OBSERVE_MANIFEST_HASH,
            "researchDataError": False,
        }])

        early_target = _target("EARLY", 0, 1)
        late_target = None
        early = _stage4("S4-T0", T0, "AVAILABLE", early_target, "MS-EARLY", "EARLY")
        late = _stage4("S4-T15", T0 + M15, late_status, late_target, "MS-LATE", "LATE")
        stage4_rows = [early, late]
        raw_by_ref = {
            "MS-EARLY": _raw("MS-EARLY", "cfg-early"),
            "MS-LATE": _raw("MS-LATE", "cfg-late"),
        }
        # Compact source retains payload refs exactly as persisted Stage4 did.
        compact = []
        for row in stage4_rows:
            c = copy.deepcopy(row)
            if row["pathSnapshotId"] == "S4-T0":
                c["features"] = {
                    "targetAwareStructureRef": {"payloadSha256": "TA-EARLY"},
                    "marketStructureResearchRef": {"sha256": "MSR-EARLY"},
                }
            else:
                c["features"] = {"marketStructureResearchRef": {"sha256": "MSR-LATE"}}
            compact.append(c)
        _jsonl(root / sp.FEATURE_PATH_FILENAME, compact)
        _jsonl(root / sp.MARKET_STRUCTURE_RAW_FILENAME, list(raw_by_ref.values()))

        stage5 = [{
            "pathSnapshotId": "S5-T15", "lifecycleId": "L1", "symbol": "AAAUSDT",
            "entryTimeMs": T0, "analysisTimeMs": T0 + M15,
        }]
        universal = [{
            "pathSnapshotId": "U-T15", "lifecycleId": "L1", "symbol": "AAAUSDT",
            "entryTimeMs": T0, "featureCutoffTimeMs": T0 + M15,
        }]
        micro = [{
            "microSnapshotId": "M-T16", "lifecycleId": "L1", "symbol": "AAAUSDT",
            "entryTimeMs": T0, "featureCutoffTimeMs": T0 + M15 + 60_000,
        }]
        q10 = [{
            "q10EpisodeId": "Q10-E1", "lifecycleId": "L1", "symbol": "AAAUSDT",
            "longEntryTimeMs": T0, "episodeTimeMs": T0 + 2 * M15,
            "chosenEntry": {"featureCutoffTimeMs": T0 + 2 * M15},
        }]
        # Physical files exist so logical artifact hashing is real, even though official source loaders are patched.
        _jsonl(root / sp.DERIVED_PATH_FILENAME, stage5)
        _jsonl(root / sp.UNIVERSAL_5M_PATH_RELATIVE, universal)
        _jsonl(root / sp.V1_MICRO_PATH_RELATIVE, micro)
        _jsonl(root / sp.Q10_CAUSAL_PATH_RELATIVE, q10)

        patches = [
            patch.object(sp, "load_and_validate_stage4_inputs", return_value=(stage4_rows, raw_by_ref)),
            patch.object(sp, "load_and_validate_stage5_outputs", return_value=(stage5, {})),
            patch.object(sp, "load_and_validate_universal_5m_outputs", return_value=(universal, {})),
            patch.object(sp, "load_and_validate_v1_micro_1m_outputs", return_value=(micro, {})),
            patch.object(sp, "load_and_validate_q10_reversal_outputs", return_value=([], q10, [])),
        ]
        return temp, root, patches, stage4_rows

    def _run_with_patches(self, root, patches):
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])
        return sp.run_structural_provenance_artifacts(root)

    def test_genesis_spec_hash_covers_operator_priority_and_version_semantics(self):
        self.assertEqual(GENESIS_V1_SPEC_HASH, compute_genesis_spec_hash())
        altered = copy.deepcopy(GENESIS_V1_SEMANTIC_MANIFEST)
        altered["statePriority"] = list(reversed(altered["statePriority"]))
        self.assertNotEqual(GENESIS_V1_SPEC_HASH, compute_genesis_spec_hash(altered))
        altered = copy.deepcopy(GENESIS_V1_SEMANTIC_MANIFEST)
        altered["comparisonOperators"]["impulseHigh"] = ">"
        self.assertNotEqual(GENESIS_V1_SPEC_HASH, compute_genesis_spec_hash(altered))
        altered = copy.deepcopy(GENESIS_V1_SEMANTIC_MANIFEST)
        altered["missingInputSemantics"]["anyRequiredFeatureMissing"] = "OTHER"
        self.assertNotEqual(GENESIS_V1_SPEC_HASH, compute_genesis_spec_hash(altered))
        altered = copy.deepcopy(GENESIS_V1_SEMANTIC_MANIFEST)
        altered["statePredicates"]["HIGH_OVEREXTENDED"]["recoveryClass"] = ["MID"]
        self.assertNotEqual(GENESIS_V1_SPEC_HASH, compute_genesis_spec_hash(altered))
        altered = copy.deepcopy(GENESIS_V1_SEMANTIC_MANIFEST)
        altered["classifierVersion"] = "GENESIS_V2"
        self.assertNotEqual(GENESIS_V1_SPEC_HASH, compute_genesis_spec_hash(altered))

    def test_not_applicable_genesis_does_not_retroactively_classify(self):
        temp, root, patches, _ = self._fixture(genesis_enabled=False)
        self.addCleanup(temp.cleanup)
        self._run_with_patches(root, patches)
        rows, _ = sp.load_and_validate_structural_provenance_outputs(root)
        self.assertTrue(rows)
        self.assertTrue(all(r["genesis"]["applicability"] == sp.GENESIS_NOT_APPLICABLE for r in rows))
        self.assertTrue(all(r["genesis"]["genesisState"] is None for r in rows))
        self.assertTrue(all(r["genesis"]["genesisSourceRecordId"] is None for r in rows))

    def test_expected_genesis_source_missing_is_hard_failure(self):
        temp, root, patches, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        (root / "research_market_context" / "candidate_context_features.jsonl").unlink()
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])
        with self.assertRaisesRegex(sp.StructuralProvenanceError, sp.GENESIS_EXPECTED_BUT_MISSING):
            sp.run_structural_provenance_artifacts(root)

    def test_exact_universes_no_skip_unavailable_and_no_later_reselection(self):
        temp, root, patches, stage4 = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        summary = self._run_with_patches(root, patches)
        rows, _ = sp.load_and_validate_structural_provenance_outputs(root)
        by_family = {f: [r for r in rows if r["consumerFamily"] == f] for f in sp.CONSUMER_FAMILIES}
        self.assertEqual({f: len(by_family[f]) for f in sp.CONSUMER_FAMILIES}, summary["consumerBindingCounts"])
        self.assertEqual(2, len(by_family[sp.CONSUMER_STAGE4]))
        for family in (sp.CONSUMER_STAGE5, sp.CONSUMER_UNIVERSAL_5M, sp.CONSUMER_PHASE4_MICRO_1M, sp.CONSUMER_Q10_REVERSAL_CAUSAL):
            self.assertEqual(1, len(by_family[family]))

        stage4_binding_by_id = {r["bindingRecordId"]: r for r in by_family[sp.CONSUMER_STAGE4]}
        # Later consumers bind true latest Stage4 row (PARTIAL), never fall back to older AVAILABLE,
        # and never duplicate/reselect its structural payload.
        for family in (sp.CONSUMER_STAGE5, sp.CONSUMER_UNIVERSAL_5M, sp.CONSUMER_PHASE4_MICRO_1M, sp.CONSUMER_Q10_REVERSAL_CAUSAL):
            r = by_family[family][0]
            pointer = r["structural"]
            self.assertEqual("STAGE4_BINDING_POINTER", pointer["bindingMode"])
            self.assertEqual("S4-T15", pointer["boundStage4PathSnapshotId"])
            self.assertEqual("PARTIAL", pointer["marketStructureQuality"])
            source_binding = stage4_binding_by_id[pointer["boundStage4BindingRecordId"]]
            self.assertEqual("LATE-15m-DS", source_binding["structural"]["sr15m"]["nearestDirectionalSupport"]["zoneId"])
            # Exact Stage4 target-aware absence propagates by pointer; early complete TP2=0 cannot leak forward.
            self.assertIsNone(source_binding["structural"]["targetAware"]["tp2"]["payload"])
            self.assertEqual("PARTIAL", source_binding["structural"]["targetAware"]["tp2"]["quality"])
            legacy = source_binding["structural"]["legacyMarketStructureResearch"]
            self.assertEqual("MSR-LATE", legacy["sourceRecordId"])
            self.assertEqual("ESTABLISHED_CURRENT_ROLE", legacy["legacyRoleLifecycleClass"])
            self.assertEqual("PARTIAL", legacy["quality"])

        # Stage4 T0 retains its exact, distinct TP2/TP3 persisted payloads.
        early = next(r for r in by_family[sp.CONSUMER_STAGE4] if r["consumerRecordId"] == "S4-T0")
        self.assertEqual(0, early["structural"]["targetAware"]["tp2"]["payload"]["rawObstructionCount"])
        self.assertEqual(1, early["structural"]["targetAware"]["tp3"]["payload"]["rawObstructionCount"])
        self.assertEqual("TA-EARLY", early["structural"]["targetAware"]["sourceTargetAwareStructureRef"]["payloadSha256"])

        # Every later BOUND Genesis record still points to the same authoritative T0 row.
        source_ids = {r["genesis"]["genesisSourceRecordId"] for r in rows}
        self.assertEqual(1, len(source_ids))
        self.assertTrue(all(r["genesis"]["genesisSourceAnalysisTimeMs"] == T0 for r in rows))
        self.assertTrue(all(r["genesis"]["genesisSourceContextVersion"] == "1.1" for r in rows))
        stage4_bindings = by_family[sp.CONSUMER_STAGE4]
        self.assertTrue(all(r["structural"]["roleLifecycle"]["selectedSupportId"] == "SUP-T0" for r in stage4_bindings))
        self.assertTrue(all(r["structural"]["roleLifecycle"]["roleLifecycleKernelVersion"] == sp.ROLE_LIFECYCLE_KERNEL_VERSION for r in stage4_bindings))
        self.assertTrue(all(r["structural"]["roleLifecycle"]["geometricSupportSelectorVersion"] == sp.GEOMETRIC_SUPPORT_SELECTOR_VERSION for r in stage4_bindings))
        self.assertTrue(all(r["structural"]["roleLifecycle"]["rolePolicyVersion"] == sp.ROLE_POLICY_VERSION for r in stage4_bindings))
        corrected = stage4_bindings[0]["structural"]["roleLifecycle"]["correctedSupport"]
        self.assertEqual("15m", corrected["selectedTimeframe"])
        self.assertEqual(0.6, corrected["selectedDistancePct"])
        self.assertEqual(0.6, corrected["selectedSignedDistancePct"])
        self.assertFalse(corrected["selectedInsideZone"])
        self.assertEqual(2, corrected["candidateCount"])
        self.assertEqual("SELECTED", corrected["selectorOutcome"])
        self.assertEqual("COMPLETE", corrected["quality"])
        self.assertIsNone(corrected["reason"])
        self.assertTrue(all(r["structural"]["roleLifecycle"]["legacyRoleLifecycleClass"] is None for r in stage4_bindings))

    def test_binding_universe_missing_row_rejected_even_with_summary_rebound(self):
        temp, root, patches, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        self._run_with_patches(root, patches)
        path = root / sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE
        rows = sp.StructuralProvenanceStore(path).payloads_in_file_order()
        rows.pop()
        sp._atomic_write_rows(path, rows)
        summary_path = root / sp.STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE
        summary = json.loads(summary_path.read_text())
        summary["bindingArtifactSha256"] = logical_artifact_sha256(path)
        summary["persistedBindingCount"] = len(rows)
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "exact binding universe mismatch"):
            sp.load_and_validate_structural_provenance_outputs(root)

    def test_source_derived_tamper_rejected_with_summary_rebound(self):
        temp, root, patches, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        self._run_with_patches(root, patches)
        path = root / sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE
        rows = sp.StructuralProvenanceStore(path).payloads_in_file_order()
        target = next(r for r in rows if r["consumerFamily"] == sp.CONSUMER_STAGE4 and r["consumerRecordId"] == "S4-T0")
        target["structural"]["sr15m"]["nearestDirectionalSupport"]["zoneId"] = "TAMPER"
        sp._atomic_write_rows(path, rows)
        summary_path = root / sp.STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE
        summary = json.loads(summary_path.read_text())
        summary["bindingArtifactSha256"] = logical_artifact_sha256(path)
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "durable reprojection mismatch"):
            sp.load_and_validate_structural_provenance_outputs(root)

    def test_future_guard_is_case_insensitive_but_allows_legit_post_entry_provenance(self):
        self.assertEqual([], sp._forbidden_paths({"postEntryMarketStructureRef": "MS1", "nested": {"postEntrySourceId": "X"}}))
        value = {
            "FinalMFE": 1,
            "nested": {"PostTouchNewPeak": True},
            "deep": {"POSTENTRYEVENTUALROLE": "R"},
            "x": {"tp_first": True, "TP2_FIRST": True, "Sl3_First": True},
        }
        paths = sp._forbidden_paths(value)
        self.assertEqual(6, len(paths))

    def test_target_aware_remaining_geometry_allowlist_is_exact_and_path_scoped(self):
        allowed = {
            "structural": {
                "targetAware": {
                    "tp2": {"payload": {
                        "bearishFvg": {"levels": [{
                            "remainingLower": 100.8,
                            "remainingUpper": 101.3,
                            "remainingDistancePct": 0.8,
                            "remainingDistanceAtr": 0.8,
                        }]},
                        "bearishLiquidityVoid": {"levels": [{
                            "remainingLower": 100.8,
                            "remainingUpper": 101.3,
                            "remainingDistancePct": 0.8,
                            "remainingDistanceAtr": 0.8,
                        }]},
                    }},
                    "tp3": {"payload": {
                        "bearishFvg": {"levels": [{
                            "remainingLower": 100.8,
                            "remainingUpper": 101.3,
                            "remainingDistancePct": 0.8,
                            "remainingDistanceAtr": 0.8,
                        }]},
                        "bearishLiquidityVoid": {"levels": []},
                    }},
                }
            }
        }
        self.assertEqual([], sp._forbidden_paths(allowed))

        forbidden = {
            "structural": {
                "remainingTrackedPath": [],
                "remainingLongMfePct": 2.0,
                "remainingLongMaePct": 1.0,
                "remainingShortMfePct": 1.5,
                "remainingExcursion": {"mfe": 2.0},
                "remainingFromV1Decision": 1.0,
                "targetAware": {
                    "tp2": {"payload": {
                        "remainingFuturePath": [],
                        "bearishFvg": {"levels": [{
                            "remainingLower": 100.8,
                            "remainingLongMfePct": 3.0,
                            "remainingFuturePeak": 110.0,
                        }]},
                    }},
                },
            },
            "arbitrary": {"remainingDistancePct": 0.5},
        }
        paths = sp._forbidden_paths(forbidden)
        self.assertIn("$.structural.remainingTrackedPath", paths)
        self.assertIn("$.structural.remainingLongMfePct", paths)
        self.assertIn("$.structural.remainingLongMaePct", paths)
        self.assertIn("$.structural.remainingShortMfePct", paths)
        self.assertIn("$.structural.remainingExcursion", paths)
        self.assertIn("$.structural.remainingFromV1Decision", paths)
        self.assertIn("$.structural.targetAware.tp2.payload.remainingFuturePath", paths)
        self.assertIn("$.structural.targetAware.tp2.payload.bearishFvg.levels[0].remainingLongMfePct", paths)
        self.assertIn("$.structural.targetAware.tp2.payload.bearishFvg.levels[0].remainingFuturePeak", paths)
        self.assertIn("$.arbitrary.remainingDistancePct", paths)

    def test_real_target_aware_remaining_geometry_projects_and_reprojects_durably(self):
        temp, root, patches, stage4_rows = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        target = build_target_aware_structure(
            _causal_target_aware_shadow(), entry_price=100.0, direction="LONG"
        )
        self.assertIsNotNone(target)
        source_tp2 = copy.deepcopy(target["targets"]["2pct"])
        source_tp3 = copy.deepcopy(target["targets"]["3pct"])
        stage4_rows[0]["features"]["targetAwareStructure"] = copy.deepcopy(target)

        self._run_with_patches(root, patches)
        rows, _ = sp.load_and_validate_structural_provenance_outputs(root)
        stage4 = next(
            row for row in rows
            if row["consumerFamily"] == sp.CONSUMER_STAGE4
            and row["consumerRecordId"] == "S4-T0"
        )
        self.assertEqual(
            sp.MARKET_STRUCTURE_PROJECTION_VERSION,
            stage4["structural"]["sourceSemanticIdentity"]["projectionVersion"],
        )
        for family_name in ("bearishFvg", "bearishLiquidityVoid"):
            for target_name, source_payload in (("tp2", source_tp2), ("tp3", source_tp3)):
                persisted = stage4["structural"]["targetAware"][target_name]["payload"][family_name]["levels"][0]
                source = source_payload[family_name]["levels"][0]
                for field in (
                    "remainingLower", "remainingUpper",
                    "remainingDistancePct", "remainingDistanceAtr",
                ):
                    self.assertEqual(source[field], persisted[field])

        # Official durable reprojection accepts the source-bound causal geometry.
        replayed, _ = sp.load_and_validate_structural_provenance_outputs(root)
        self.assertEqual(rows, replayed)

        # Allowed does not mean unbound: any persisted geometry mutation is rejected
        # even when the non-authoritative summary is rebound.
        path = root / sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE
        persisted_rows = sp.StructuralProvenanceStore(path).payloads_in_file_order()
        target_row = next(
            row for row in persisted_rows
            if row["consumerFamily"] == sp.CONSUMER_STAGE4
            and row["consumerRecordId"] == "S4-T0"
        )
        target_row["structural"]["targetAware"]["tp2"]["payload"]["bearishFvg"]["levels"][0]["remainingLower"] += 0.01
        sp._atomic_write_rows(path, persisted_rows)
        summary_path = root / sp.STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE
        summary = json.loads(summary_path.read_text())
        summary["bindingArtifactSha256"] = logical_artifact_sha256(path)
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "durable reprojection mismatch"):
            sp.load_and_validate_structural_provenance_outputs(root)

    def test_target_aware_remaining_geometry_does_not_relax_temporal_causality(self):
        with self.assertRaisesRegex(ValueError, "analysisTimeMs sonrasında olamaz"):
            build_target_aware_structure(
                _causal_target_aware_shadow(source_time_ms=T0 + 1),
                entry_price=100.0,
                direction="LONG",
            )

        shadow = _causal_target_aware_shadow(source_time_ms=T0)
        fvg = shadow["marketStructure"]["timeframes"]["15m"]["imbalance"]["all"][0]
        fvg["firstTouchAtMs"] = T0 + 1
        with self.assertRaisesRegex(ValueError, "analysisTimeMs sonrasında olamaz"):
            build_target_aware_structure(shadow, entry_price=100.0, direction="LONG")

    def test_binding_spec_hash_covers_lookup_applicability_none_unavailable(self):
        base = copy.deepcopy(sp.STRUCTURAL_PROVENANCE_BINDING_MANIFEST)
        self.assertEqual(sp.STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH, sp._hash_json(base))
        for mutation in (
            lambda m: m.__setitem__("latestStage4AvailabilityFilter", "AVAILABLE_ONLY"),
            lambda m: m.__setitem__("genesisApplicability", "datasetRole"),
            lambda m: m["noneVsUnavailable"].__setitem__("partialOrUnavailableTargetSource", "rawObstructionCount=0"),
            lambda m: m["futureAllowedStructuralGeometryPaths"].append(
                "$.structural.targetAware.tp2.payload.remainingAnything"
            ),
        ):
            m = copy.deepcopy(base)
            mutation(m)
            self.assertNotEqual(sp.STRUCTURAL_PROVENANCE_BINDING_SPEC_HASH, sp._hash_json(m))

    def test_latest_unavailable_stage4_is_not_skipped_for_later_consumer(self):
        temp, root, patches, _ = self._fixture(genesis_enabled=True, late_status="UNAVAILABLE")
        self.addCleanup(temp.cleanup)
        self._run_with_patches(root, patches)
        rows, _ = sp.load_and_validate_structural_provenance_outputs(root)
        for family in (sp.CONSUMER_STAGE5, sp.CONSUMER_UNIVERSAL_5M, sp.CONSUMER_PHASE4_MICRO_1M, sp.CONSUMER_Q10_REVERSAL_CAUSAL):
            row = next(r for r in rows if r["consumerFamily"] == family)
            self.assertEqual("S4-T15", row["structural"]["boundStage4PathSnapshotId"])
            self.assertEqual("UNAVAILABLE", row["structural"]["marketStructureQuality"])
            source = next(
                s for s in rows
                if s["consumerFamily"] == sp.CONSUMER_STAGE4
                and s["bindingRecordId"] == row["structural"]["boundStage4BindingRecordId"]
            )
            self.assertEqual("UNAVAILABLE", source["structural"]["targetAware"]["tp2"]["quality"])
            self.assertIsNone(source["structural"]["targetAware"]["tp2"]["payload"])

    def test_extra_persisted_binding_and_duplicate_source_consumer_fail_closed(self):
        temp, root, patches, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        self._run_with_patches(root, patches)
        path = root / sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE
        rows = sp.StructuralProvenanceStore(path).payloads_in_file_order()
        extra = copy.deepcopy(rows[0])
        extra["consumerRecordId"] = "EXTRA-CONSUMER"
        extra["bindingRecordId"] = sp._record_id(
            extra["datasetId"], extra["consumerFamily"], extra["consumerRecordId"],
            extra["lifecycleId"], extra["featureCutoffTimeMs"],
        )
        rows.append(extra)
        sp._atomic_write_rows(path, rows)
        summary_path = root / sp.STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE
        summary = json.loads(summary_path.read_text())
        summary["bindingArtifactSha256"] = logical_artifact_sha256(path)
        summary["persistedBindingCount"] = len(rows)
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "exact binding universe mismatch"):
            sp.load_and_validate_structural_provenance_outputs(root)

        # A duplicated authoritative consumer ID is rejected before writing any binding.
        temp2, root2, patches2, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp2.cleanup)
        duplicate_stage5 = [
            {"pathSnapshotId": "DUP", "lifecycleId": "L1", "symbol": "AAAUSDT", "entryTimeMs": T0, "analysisTimeMs": T0 + M15},
            {"pathSnapshotId": "DUP", "lifecycleId": "L1", "symbol": "AAAUSDT", "entryTimeMs": T0, "analysisTimeMs": T0 + 2*M15},
        ]
        patches2[1] = patch.object(sp, "load_and_validate_stage5_outputs", return_value=(duplicate_stage5, {}))
        for pp in patches2:
            pp.start()
        self.addCleanup(lambda: [pp.stop() for pp in reversed(patches2)])
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "Duplicate consumer ID"):
            sp.run_structural_provenance_artifacts(root2)

    def test_zero_network_wrapper_and_sealed_resolver_parity(self):
        temp, root, patches, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        for pp in patches:
            pp.start()
        self.addCleanup(lambda: [pp.stop() for pp in reversed(patches)])
        import main
        with patch.object(main, "get_json", side_effect=AssertionError("network forbidden")):
            summary = main.run_phase8_genesis_sr_provenance_artifacts(root)
        self.assertEqual(0, summary["marketDataRequestCount"])
        plain_rows, _ = sp.load_and_validate_structural_provenance_outputs(root)
        path = root / sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE
        from artifact_catalog import _seal_one_jsonl
        sealed = _seal_one_jsonl(path)["target"]
        path.unlink()
        self.assertTrue(sealed.exists())
        sealed_rows, _ = sp.load_and_validate_structural_provenance_outputs(root)
        self.assertEqual(plain_rows, sealed_rows)

    def test_future_structural_confirmation_timestamp_rejected(self):
        row = _stage4("S4-X", T0, "AVAILABLE", _target("X", 0, 0), "MS-X", "X")
        row["marketStructureSummary"]["semantic"]["15m"]["nearestDirectionalSupport"]["validatedAtMs"] = T0 + 1
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "Future structural semantic timestamp"):
            sp._stage4_projection(
                root=Path("."), row=row, raw_by_ref={"MS-X": _raw("MS-X", "cfg-x")}, compact_row=row,
                stage4_feature_sha="a", stage4_raw_sha="b", role_sources={}, role_sha=None,
            )

    def test_stale_market_structure_version_rejected(self):
        temp, root, patches, stage4 = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        stale_raw = {
            "MS-EARLY": _raw("MS-EARLY", "cfg-early"),
            "MS-LATE": _raw("MS-LATE", "cfg-late"),
        }
        stale_raw["MS-EARLY"]["engineVersion"] = "OLD"
        patches[0] = patch.object(sp, "load_and_validate_stage4_inputs", return_value=(stage4, stale_raw))
        for pp in patches:
            pp.start()
        self.addCleanup(lambda: [pp.stop() for pp in reversed(patches)])
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "Mixed/stale MarketStructure version"):
            sp.run_structural_provenance_artifacts(root)

    def test_catalog_registers_structural_provenance_without_storage_layout_change(self):
        rel = sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE.as_posix()
        self.assertIn(rel, SEALABLE_JSONL_PATHS)
        self.assertEqual("STRUCTURAL_PROVENANCE", _logical_group(rel))

    def test_source_sha_tamper_and_stale_role_policy_semantics_rejected(self):
        temp, root, patches, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        self._run_with_patches(root, patches)
        path = root / sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE
        rows = sp.StructuralProvenanceStore(path).payloads_in_file_order()
        source = next(r for r in rows if r["consumerFamily"] == sp.CONSUMER_STAGE4)
        source["structural"]["sourceStage4FeatureArtifactSha256"] = "0" * 64
        sp._atomic_write_rows(path, rows)
        summary_path = root / sp.STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE
        summary = json.loads(summary_path.read_text())
        summary["bindingArtifactSha256"] = logical_artifact_sha256(path)
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "durable reprojection mismatch"):
            sp.load_and_validate_structural_provenance_outputs(root)

        temp2, root2, patches2, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp2.cleanup)
        role_path = root2 / "role_policy_observations.jsonl"
        role_rows = [json.loads(line) for line in role_path.read_text().splitlines() if line.strip()]
        role_rows[0]["policyVersion"] = "old-role-policy"
        _jsonl(role_path, role_rows)
        for pp in patches2:
            pp.start()
        self.addCleanup(lambda: [pp.stop() for pp in reversed(patches2)])
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "Mixed/stale role-policy"):
            sp.run_structural_provenance_artifacts(root2)

    def test_corrected_support_source_schema_and_legacy_readability(self):
        self.assertEqual("role-policy-observation-v1.1.0", sp.ROLE_POLICY_OBSERVATION_SCHEMA_VERSION)
        self.assertEqual("1.1", sp.STRUCTURAL_PROVENANCE_SCHEMA_VERSION)
        self.assertEqual("1.1", sp.STRUCTURAL_PROVENANCE_BINDING_DEFINITION_VERSION)

        temp, root, patches, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        role_path = root / "role_policy_observations.jsonl"
        legacy = [json.loads(line) for line in role_path.read_text().splitlines() if line.strip()]
        for field in (
            "rolePolicyObservationSchemaVersion", "selectedTimeframe",
            "selectedDistancePct", "selectedSignedDistancePct",
            "selectedInsideZone", "candidateCount",
            "geometricSupportSelectorVersion",
            "geometricSupportSelectorSemanticManifestHash", "rolePolicyVersion",
        ):
            legacy[0].pop(field, None)
        _jsonl(role_path, legacy)

        # The generic durable source reader remains backward-compatible.
        sources, _ = sp._role_policy_sources(root)
        self.assertIn(("L1", T0), sources)
        # But an unversioned legacy row cannot be claimed as current corrected
        # support provenance.
        for pp in patches:
            pp.start()
        try:
            with self.assertRaisesRegex(sp.StructuralProvenanceError, "PROVENANCE_INCOMPLETE"):
                sp.run_structural_provenance_artifacts(root)
        finally:
            for pp in reversed(patches):
                pp.stop()

    def test_none_vs_unavailable_corrected_support_regression(self):
        temp, root, patches, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        role_path = root / "role_policy_observations.jsonl"
        rows = [json.loads(line) for line in role_path.read_text().splitlines() if line.strip()]
        source = rows[0]
        source.update({
            "selectedSupportId": None,
            "selectedTimeframe": None,
            "selectedDistancePct": None,
            "selectedSignedDistancePct": None,
            "selectedInsideZone": None,
            "candidateCount": 0,
            "selectorOutcome": "NO_APPLICABLE_SUPPORT",
            "roleLifecycleStage": None,
        })
        _jsonl(role_path, rows)
        for pp in patches:
            pp.start()
        try:
            sp.run_structural_provenance_artifacts(root)
            persisted, _ = sp.load_and_validate_structural_provenance_outputs(root)
        finally:
            for pp in reversed(patches):
                pp.stop()
        stage4 = next(r for r in persisted if r["consumerFamily"] == sp.CONSUMER_STAGE4)
        corrected = stage4["structural"]["roleLifecycle"]["correctedSupport"]
        self.assertIsNone(corrected["selectedSupportId"])
        self.assertEqual("NO_APPLICABLE_SUPPORT", corrected["selectorOutcome"])
        self.assertEqual(sp.QUALITY_COMPLETE, corrected["quality"])
        self.assertEqual("NO_APPLICABLE_SUPPORT", corrected["reason"])
        self.assertEqual(0, corrected["candidateCount"])

        temp2, root2, patches2, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp2.cleanup)
        (root2 / "role_policy_observations.jsonl").unlink()
        for pp in patches2:
            pp.start()
        try:
            sp.run_structural_provenance_artifacts(root2)
            persisted2, _ = sp.load_and_validate_structural_provenance_outputs(root2)
        finally:
            for pp in reversed(patches2):
                pp.stop()
        stage4_2 = next(r for r in persisted2 if r["consumerFamily"] == sp.CONSUMER_STAGE4)
        unavailable = stage4_2["structural"]["roleLifecycle"]["correctedSupport"]
        self.assertIsNone(unavailable["selectedSupportId"])
        self.assertIsNone(unavailable["selectorOutcome"])
        self.assertEqual(sp.QUALITY_UNAVAILABLE, unavailable["quality"])
        self.assertEqual(
            "ROLE_LIFECYCLE_SOURCE_NOT_PERSISTED_AT_T0", unavailable["reason"]
        )
        self.assertIsNone(unavailable["candidateCount"])

    def test_phase8_corrected_support_row_tamper_matrix_rejected_with_summary_rebound(self):
        mutations = {
            "selectedSupportId": "SUP-TAMPER",
            "selectedTimeframe": "1h",
            "selectedDistancePct": 0.61,
            "selectedSignedDistancePct": 0.62,
            "selectedInsideZone": True,
            "candidateCount": 3,
            "selectorOutcome": "NO_APPLICABLE_SUPPORT",
            "geometricSupportSelectorVersion": "TAMPERED_SELECTOR_VERSION",
            "geometricSupportSelectorSemanticManifestHash": "0" * 64,
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                temp, root, patches, _ = self._fixture(genesis_enabled=True)
                try:
                    for pp in patches:
                        pp.start()
                    sp.run_structural_provenance_artifacts(root)
                    path = root / sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE
                    rows = sp.StructuralProvenanceStore(path).payloads_in_file_order()
                    stage4 = next(
                        r for r in rows if r["consumerFamily"] == sp.CONSUMER_STAGE4
                    )
                    stage4["structural"]["roleLifecycle"]["correctedSupport"][field] = value
                    sp._atomic_write_rows(path, rows)
                    summary_path = root / sp.STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE
                    summary = json.loads(summary_path.read_text())
                    summary["bindingArtifactSha256"] = logical_artifact_sha256(path)
                    summary_path.write_text(json.dumps(summary), encoding="utf-8")
                    with self.assertRaisesRegex(
                        sp.StructuralProvenanceError, "durable reprojection mismatch"
                    ):
                        sp.load_and_validate_structural_provenance_outputs(root)
                finally:
                    for pp in reversed(patches):
                        pp.stop()
                    temp.cleanup()

    def test_source_side_corrected_support_tamper_rejects_old_binding(self):
        mutations = {
            "geometricSupportSelectorVersion": "TAMPERED_SELECTOR_VERSION",
            "geometricSupportSelectorSemanticManifestHash": "f" * 64,
            "selectedTimeframe": "1h",
            "selectedDistancePct": 0.91,
            "candidateCount": 7,
            "selectorOutcome": "NO_APPLICABLE_SUPPORT",
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                temp, root, patches, _ = self._fixture(genesis_enabled=True)
                try:
                    for pp in patches:
                        pp.start()
                    sp.run_structural_provenance_artifacts(root)
                    role_path = root / "role_policy_observations.jsonl"
                    source_rows = [
                        json.loads(line)
                        for line in role_path.read_text().splitlines()
                        if line.strip()
                    ]
                    source_rows[0][field] = value
                    _jsonl(role_path, source_rows)
                    with self.assertRaises(sp.StructuralProvenanceError):
                        sp.load_and_validate_structural_provenance_outputs(root)
                finally:
                    for pp in reversed(patches):
                        pp.stop()
                    temp.cleanup()

    def test_complete_no_support_is_distinct_from_unavailable_source(self):
        complete = {
            "semantic": {
                "15m": {
                    "nearestActiveSupport": None, "nearestActiveResistance": None,
                    "nearestDirectionalSupport": None, "nearestDirectionalResistance": None,
                    "decisionSupportIds": [], "decisionResistanceIds": [],
                }
            }
        }
        projected = sp._nearest_projection(complete, "15m", sp.QUALITY_COMPLETE)
        self.assertEqual(sp.QUALITY_COMPLETE, projected["quality"])
        self.assertIsNone(projected["nearestDirectionalSupport"])
        self.assertEqual([], projected["decisionSupportIds"])
        unavailable = sp._nearest_projection({}, "15m", sp.QUALITY_UNAVAILABLE)
        self.assertEqual(sp.QUALITY_UNAVAILABLE, unavailable["quality"])
        self.assertIsNone(unavailable["decisionSupportIds"])

    def test_entry_telemetry_representation_normalizes_to_frozen_semantic_identity(self):
        summary = _summary("AVAILABLE", "ENTRY")
        raw = _raw("MS-ENTRY", "cfg-entry")
        raw["data"]["projectionVersion"] = (
            f"{MARKET_STRUCTURE_PROJECTION_VERSION}+entry-telemetry"
        )
        identity = sp._validate_current_sr_identity(
            raw, summary, is_entry_snapshot=True,
        )
        self.assertEqual(
            MARKET_STRUCTURE_PROJECTION_VERSION,
            identity["projectionVersion"],
        )
        self.assertEqual(
            f"{MARKET_STRUCTURE_PROJECTION_VERSION}+entry-telemetry",
            raw["data"]["projectionVersion"],
        )

    def test_entry_telemetry_representation_rejected_on_non_entry_and_stale_suffixes(self):
        summary = _summary("AVAILABLE", "ENTRY")
        raw = _raw("MS-ENTRY", "cfg-entry")
        raw["data"]["projectionVersion"] = (
            f"{MARKET_STRUCTURE_PROJECTION_VERSION}+entry-telemetry"
        )
        with self.assertRaisesRegex(
            sp.StructuralProvenanceError, "non-entry Stage4 row"
        ):
            sp._validate_current_sr_identity(
                raw, summary, is_entry_snapshot=False,
            )

        invalid = (
            f"{MARKET_STRUCTURE_PROJECTION_VERSION}+anything",
            f"{MARKET_STRUCTURE_PROJECTION_VERSION}+entry-telemetry-extra",
            "2.6-shadow",
            "2.8-shadow",
        )
        for projection in invalid:
            with self.subTest(projection=projection):
                tampered = copy.deepcopy(raw)
                tampered["data"]["projectionVersion"] = projection
                with self.assertRaisesRegex(
                    sp.StructuralProvenanceError,
                    "Mixed/stale MarketStructure projection",
                ):
                    sp._validate_current_sr_identity(
                        tampered, summary, is_entry_snapshot=True,
                    )

    def test_real_stage4_entry_snapshot_entry_telemetry_phase8_integration(self):
        from post_entry_research.collector import _build_feature_row
        from post_entry_research.scheduler import get_due_snapshot_obligations
        from test_post_entry_stage4 import (
            ENTRY, observation, repository_with_tracker, thresholds,
        )
        from test_post_entry_stage4_hardening import available_ms_shadow

        repo = repository_with_tracker("L1", "TESTUSDT", ENTRY)
        obligation = get_due_snapshot_obligations(repo, ENTRY)[0]
        stage4_row, raw = _build_feature_row(
            obligation,
            observation(
                "TESTUSDT", ENTRY,
                market_structure=available_ms_shadow("TESTUSDT", ENTRY),
            ),
            observation_source="POINT_IN_TIME_FETCH",
            thresholds=thresholds(),
        )
        self.assertTrue(stage4_row["isEntrySnapshot"])
        self.assertEqual(stage4_row["analysisTimeMs"], stage4_row["entryTimeMs"])
        self.assertIsNotNone(raw)
        raw_before = copy.deepcopy(raw)
        self.assertEqual(
            f"{MARKET_STRUCTURE_PROJECTION_VERSION}+entry-telemetry",
            raw["data"]["projectionVersion"],
        )
        telemetry = raw["data"]["summary"]["semantic"]["15m"].get("telemetry")
        self.assertIsInstance(telemetry, dict)
        self.assertEqual(
            {"levels", "corridor", "fvgCandidates"}, set(telemetry),
        )

        projected = sp._stage4_projection(
            root=Path("."),
            row=stage4_row,
            raw_by_ref={raw["marketStructureRef"]: raw},
            compact_row=stage4_row,
            stage4_feature_sha="stage4-feature-sha",
            stage4_raw_sha="stage4-ms-sha",
            role_sources={},
            role_sha=None,
        )
        self.assertEqual(
            MARKET_STRUCTURE_PROJECTION_VERSION,
            projected["sourceSemanticIdentity"]["projectionVersion"],
        )
        self.assertEqual(raw_before, raw)

    def test_entry_telemetry_phase8_durable_reprojection_and_projection_tamper_rejection(self):
        temp, root, patches, stage4_rows = self._fixture(genesis_enabled=True)
        self.addCleanup(temp.cleanup)
        entry_row = next(row for row in stage4_rows if row["isEntrySnapshot"])
        # Replace the Stage4 source-loader patch with an exact entry-telemetry
        # raw representation while retaining the same frozen semantic source.
        raw_rows = {
            "MS-EARLY": _raw("MS-EARLY", "cfg-early"),
            "MS-LATE": _raw("MS-LATE", "cfg-late"),
        }
        raw_rows["MS-EARLY"]["data"]["projectionVersion"] = (
            f"{MARKET_STRUCTURE_PROJECTION_VERSION}+entry-telemetry"
        )
        patches[0] = patch.object(
            sp, "load_and_validate_stage4_inputs",
            return_value=(stage4_rows, raw_rows),
        )
        _jsonl(root / sp.MARKET_STRUCTURE_RAW_FILENAME, list(raw_rows.values()))

        for pp in patches:
            pp.start()
        try:
            sp.run_structural_provenance_artifacts(root)
            persisted, _ = sp.load_and_validate_structural_provenance_outputs(root)
            entry_binding = next(
                row for row in persisted
                if row["consumerFamily"] == sp.CONSUMER_STAGE4
                and row["consumerRecordId"] == entry_row["pathSnapshotId"]
            )
            self.assertEqual(
                MARKET_STRUCTURE_PROJECTION_VERSION,
                entry_binding["structural"]["sourceSemanticIdentity"]
                ["projectionVersion"],
            )

            raw_rows["MS-EARLY"]["data"]["projectionVersion"] = (
                f"{MARKET_STRUCTURE_PROJECTION_VERSION}+entry-telemetry-extra"
            )
            _jsonl(root / sp.MARKET_STRUCTURE_RAW_FILENAME, list(raw_rows.values()))
            with self.assertRaisesRegex(
                sp.StructuralProvenanceError,
                "Mixed/stale MarketStructure projection",
            ):
                sp.load_and_validate_structural_provenance_outputs(root)
        finally:
            for pp in reversed(patches):
                pp.stop()

    def test_deterministic_fresh_runs_are_byte_identical(self):
        temp1, root1, patches1, _ = self._fixture(genesis_enabled=True)
        temp2, root2, patches2, _ = self._fixture(genesis_enabled=True)
        self.addCleanup(temp1.cleanup); self.addCleanup(temp2.cleanup)
        for pp in patches1: pp.start()
        try:
            sp.run_structural_provenance_artifacts(root1)
        finally:
            for pp in reversed(patches1): pp.stop()
        for pp in patches2: pp.start()
        try:
            sp.run_structural_provenance_artifacts(root2)
        finally:
            for pp in reversed(patches2): pp.stop()
        self.assertEqual(
            (root1 / sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE).read_bytes(),
            (root2 / sp.STRUCTURAL_PROVENANCE_PATH_RELATIVE).read_bytes(),
        )
        self.assertEqual(
            json.loads((root1 / sp.STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE).read_text()),
            json.loads((root2 / sp.STRUCTURAL_PROVENANCE_SUMMARY_RELATIVE).read_text()),
        )

    def test_noncomplete_stage4_cannot_carry_complete_target_aware_zero(self):
        row = _stage4("S4-X", T0, "PARTIAL", _target("BAD", 0, 0), "MS-X", "BAD")
        raw = {"MS-X": _raw("MS-X", "cfg-x")}
        with self.assertRaisesRegex(sp.StructuralProvenanceError, "non-COMPLETE"):
            sp._stage4_projection(
                root=Path("."), row=row, raw_by_ref=raw, compact_row=row,
                stage4_feature_sha="a", stage4_raw_sha="b", role_sources={}, role_sha=None,
            )


if __name__ == "__main__":
    unittest.main()
