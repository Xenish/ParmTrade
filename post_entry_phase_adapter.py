"""Dependency-injected adapter from Stage-5 artifacts to production market-phase math.

The post_entry_research package remains independent from main.py. This adapter imports
main only to reuse the existing pure phase inference/hysteresis helpers; it performs no
market acquisition and no scanner/lifecycle writes.
"""
from __future__ import annotations

import copy
from typing import Mapping

import main


_MISSING_T0_REASON = "MISSING_T0_MARKET_PHASE_STATE"


class MainMarketPhaseReplayAdapter:
    def initialize(self, stage4_row: Mapping):
        features = stage4_row["features"]
        is_t0 = stage4_row.get("isEntrySnapshot") is True and stage4_row.get("analysisTimeMs") == stage4_row.get("entryTimeMs")
        timeline_truth = stage4_row.get("observationSource") == "TIMELINE_REUSE"
        phase = features.get("marketPhase")

        if not is_t0 or not timeline_truth or phase not in main.MARKET_PHASES:
            return None, {
                "quality": "PARTIAL",
                "candidate": None,
                "phase": None,
                "confirmationCount": None,
                "reasonCodes": [_MISSING_T0_REASON],
                "changed": False,
                "initializedFromLegacy": False,
                "marketPhaseHistoryComplete": False,
                "marketPhaseVersion": features.get("marketPhaseVersion") or main.MARKET_PHASE_VERSION,
            }

        candidate = features.get("marketPhaseCandidate")
        if candidate not in main.MARKET_PHASES:
            candidate = None
        reasons = copy.deepcopy(features.get("marketPhaseReasonCodes") or ["INITIAL_LEGACY_PHASE"])
        count = features.get("phaseConfirmationCount")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            count = 0

        state = main.empty_market_phase_lifecycle()
        state.update({
            "initialMarketPhase": phase,
            "latestMarketPhase": phase,
            "latestMarketPhaseReasonCodes": copy.deepcopy(reasons),
            "phaseHistory": [{
                "phase": phase,
                "enteredAt": stage4_row["analysisTimeMs"],
                "reasonCodes": copy.deepcopy(reasons),
            }],
            "pendingPhaseCandidate": None,
            "pendingPhaseCount": 0,
            "latestPhaseFeatureSnapshot": main.extract_market_phase_features(features),
            "marketPhaseVersion": features.get("marketPhaseVersion") or main.MARKET_PHASE_VERSION,
        })
        result = {
            "quality": "COMPLETE" if features.get("dataQuality") == "COMPLETE" else "PARTIAL",
            "candidate": candidate,
            "phase": phase,
            "confirmationCount": count,
            "reasonCodes": reasons,
            "changed": False,
            "initializedFromLegacy": True,
            "marketPhaseHistoryComplete": True,
            "marketPhaseVersion": state["marketPhaseVersion"],
        }
        return state, result

    def advance(self, state, stage4_row: Mapping):
        features = stage4_row["features"]
        current = main.extract_market_phase_features(features)
        previous = state.get("latestPhaseFeatureSnapshot")
        inference = main.infer_market_phase_candidate(current, previous, state)
        candidate = inference["candidate"]
        reasons = copy.deepcopy(inference["reasonCodes"])
        quality = "COMPLETE" if features.get("dataQuality") == "COMPLETE" else "PARTIAL"

        if features.get("dataQuality") == "PARTIAL":
            result = {
                "quality": quality,
                "candidate": candidate,
                "phase": state["latestMarketPhase"],
                "confirmationCount": int(state.get("pendingPhaseCount") or 0),
                "reasonCodes": reasons,
                "changed": False,
                "initializedFromLegacy": False,
                "marketPhaseHistoryComplete": True,
                "marketPhaseVersion": state.get("marketPhaseVersion") or main.MARKET_PHASE_VERSION,
            }
            return state, result

        applied = main.apply_market_phase_candidate(
            state, candidate, reasons, stage4_row["analysisTimeMs"]
        )
        state["latestPhaseFeatureSnapshot"] = copy.deepcopy(current)
        result = {
            "quality": quality,
            "candidate": applied["candidate"],
            "phase": applied["phase"],
            "confirmationCount": applied["confirmationCount"],
            "reasonCodes": copy.deepcopy(applied["reasonCodes"]),
            "changed": applied["changed"],
            "initializedFromLegacy": False,
            "marketPhaseHistoryComplete": True,
            "marketPhaseVersion": state.get("marketPhaseVersion") or main.MARKET_PHASE_VERSION,
        }
        return state, result
