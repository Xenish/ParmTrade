import copy
import hashlib
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import main

from long_entry_policy.views import (
    LONG_ENTRY_VIEWS_MANIFEST_HASH,
    LONG_ENTRY_VIEWS_VERSION,
    build_long_entry_views,
    get_long_entry_views_manifest,
    referenced_result_indexes,
)


def _candidate(symbol, eligible, *, index):
    return {
        "symbol": symbol,
        "candidateObservationId": f"OBS:{symbol}:{index}",
        "signalTimeMs": index,
        "rawFeature": {"unchanged": True},
        "longEligibility": {
            "consumerScope": "LONG_ENTRY_ONLY",
            "eligible": eligible,
            "decision": "PASS" if eligible else "REJECT",
        },
        "marketStructureRolePolicy": {
            "desiredDecision": "REJECT",
            "effectiveDecision": "PASS_THROUGH",
        },
    }


class LongEntryViewsContractTest(unittest.TestCase):
    def test_manifest_version_and_hash_are_frozen_and_reproducible(self):
        manifest = get_long_entry_views_manifest()
        self.assertEqual(manifest["contractVersion"], LONG_ENTRY_VIEWS_VERSION)
        encoded = json.dumps(
            manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")
        self.assertEqual(hashlib.sha256(encoded).hexdigest(), LONG_ENTRY_VIEWS_MANIFEST_HASH)

    def test_views_are_deterministic_non_mutating_and_reference_canonical_order(self):
        candidates = [
            _candidate("PASSUSDT", True, index=10),
            _candidate("STOPUSDT", False, index=20),
        ]
        before = copy.deepcopy(candidates)
        first = build_long_entry_views(candidates)
        second = build_long_entry_views(candidates)
        self.assertEqual(first, second)
        self.assertEqual(candidates, before)
        self.assertEqual(referenced_result_indexes(first, "rawCandidates"), (0, 1))
        self.assertEqual(referenced_result_indexes(first, "longEntryResults"), (0,))
        self.assertEqual(
            referenced_result_indexes(first, "longSuppressedResults"), (1,)
        )
        self.assertEqual(
            referenced_result_indexes(first, "reverseShortSourceResults"),
            (0, 1),
        )

    def test_role_policy_observe_never_changes_long_membership(self):
        candidate = _candidate("PASSUSDT", True, index=10)
        candidate["marketStructureRolePolicy"].update({
            "desiredDecision": "REJECT",
            "effectiveSignalStatus": "WATCH",
        })
        views = build_long_entry_views([candidate])
        self.assertFalse(views["rolePolicyEnforced"])
        self.assertEqual(views["longEntryResults"]["count"], 1)
        self.assertEqual(views["longSuppressedResults"]["count"], 0)

    def test_prod4_toggle_changes_only_long_views(self):
        eligible = _candidate("TESTUSDT", True, index=10)
        suppressed = copy.deepcopy(eligible)
        suppressed["longEligibility"].update({
            "eligible": False,
            "decision": "REJECT",
        })
        enabled_views = build_long_entry_views([eligible])
        suppressed_views = build_long_entry_views([suppressed])
        self.assertEqual(
            enabled_views["rawCandidates"], suppressed_views["rawCandidates"]
        )
        self.assertEqual(
            enabled_views["reverseShortSourceResults"],
            suppressed_views["reverseShortSourceResults"],
        )
        self.assertNotEqual(
            enabled_views["longEntryResults"],
            suppressed_views["longEntryResults"],
        )
        self.assertNotEqual(
            enabled_views["longSuppressedResults"],
            suppressed_views["longSuppressedResults"],
        )

    def test_legacy_candidate_without_sidecar_remains_pass_through(self):
        views = build_long_entry_views([{
            "symbol": "LEGACYUSDT",
            "signalTimeMs": 10,
        }])
        self.assertEqual(views["longEntryResults"]["count"], 1)
        self.assertEqual(views["longSuppressedResults"]["count"], 0)

    def test_invalid_candidate_or_view_reference_fails_closed(self):
        with self.assertRaises(TypeError):
            build_long_entry_views(["not-a-mapping"])
        with self.assertRaises(ValueError):
            referenced_result_indexes({
                "longEntryResults": {"references": [{"resultIndex": -1}]}
            }, "longEntryResults")

    def test_live_writer_preserves_raw_results_and_adds_reference_views(self):
        candidates = [
            _candidate("PASSUSDT", True, index=10),
            _candidate("STOPUSDT", False, index=20),
        ]
        before = copy.deepcopy(candidates)

        class Context:
            @staticmethod
            def to_dict():
                return {"mode": "LIVE"}

        with TemporaryDirectory() as temporary, patch(
            "main.RESULTS_PATH", Path(temporary) / "scan_results.json"
        ):
            main.write_results_json("now", Context(), {}, {}, candidates)
            output = json.loads(main.RESULTS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(candidates, before)
        self.assertEqual(output["results"], before)
        self.assertEqual(output["views"]["rawCandidates"]["count"], 2)
        self.assertEqual(output["views"]["longEntryResults"]["count"], 1)
        self.assertEqual(output["views"]["longSuppressedResults"]["count"], 1)
        self.assertEqual(
            output["views"]["reverseShortSourceResults"]["count"], 2
        )

    def test_terminal_table_contains_only_long_eligible_candidate(self):
        candidates = [
            _candidate("PASSUSDT", True, index=10),
            _candidate("STOPUSDT", False, index=20),
        ]
        for candidate in candidates:
            candidate.update({
                "signalEvent": "NEW",
                "signalStatus": "CONFIRMED",
                "score": 80,
                "scores": {},
                "setupType": "SETUP",
                "priceChange1hPct": 5.0,
                "normalizedMove1h": 2.0,
                "relativeVolume15m": 3.0,
                "spotConfirmation": "STRONG",
                "trend1h": "UP",
                "warnings": [],
            })
        summary = {
            "activeSymbols": 2,
            "volumeFilteredSymbols": 2,
            "prefilterPassedSymbols": 2,
            "hourlyAnalyzedSymbols": 2,
            "failedSymbols": 0,
            "matchedSymbols": 2,
            "watchSymbols": 0,
            "confirmedSymbols": 2,
            "spotValidatedSymbols": 2,
            "newSignals": 2,
            "updatedSignals": 0,
            "upgradedSignals": 0,
            "downgradedSignals": 0,
            "unchangedSignals": 0,
            "expiredSignals": 0,
            "evaluatedOutcomeHorizons": 0,
            "completedOutcomeSignals": 0,
            "pendingOutcomeSignals": 2,
            "failedOutcomeSymbols": 0,
        }
        stream = StringIO()
        with patch("sys.stdout", stream):
            main.print_results(summary, candidates)
        rendered = stream.getvalue()
        self.assertIn("PROD-4 LONG giriş adayı: 1", rendered)
        self.assertIn("PROD-4 ile LONG bastırılan: 1", rendered)
        self.assertIn("PASSUSDT", rendered)
        self.assertNotIn("STOPUSDT", rendered)


if __name__ == "__main__":
    unittest.main()
