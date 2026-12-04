"""Causal history view and full observation parity checks."""
import ast
import copy
import subprocess
import unittest
from unittest.mock import patch
import main
from test_stage4_preparation import BASELINE
from test_post_entry_stage4 import ENTRY, IV15, IV1H, series, oi_series


def reference_history_functions():
    code = subprocess.check_output(["git", "show", BASELINE + ":main.py"])
    names = {"_market_structure_history_contiguous_through", "market_structure_history_covers", "build_post_entry_point_in_time_observation"}
    nodes = [node for node in ast.parse(code).body if isinstance(node, ast.FunctionDef) and node.name in names]
    env = vars(main).copy()
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "baseline:main.py", "exec"), env)
    return env


def observation_from_history(function, history):
    """Only network acquisition is frozen; native feature/structure code runs."""
    trace = []
    def candles(symbol, interval, limit, *args, **kwargs):
        trace.append(("candles", interval))
        return series(200, IV15 if interval == "15m" else IV1H, ENTRY)[-limit:]
    def oi(*args):
        trace.append(("oi",))
        return oi_series()
    def funding(*args):
        trace.append(("funding",))
        return .01
    def spot(*args, **kwargs):
        trace.append(("spot",))
        return None, "NO_SPOT_PAIR", 0
    def denied(*args, **kwargs):
        raise AssertionError("Network forbidden in preparation checks")
    main.HISTORICAL_LEVEL_REGISTRY_CACHE.clear()
    with patch.dict(function.__globals__, {
        "get_futures_klines": candles, "get_open_interest_history": oi,
        "get_historical_funding_rate": funding, "spot_confirmation": spot,
        "get_json": denied,
    }):
        result = function("TESTUSDT", ENTRY, spot_symbols=set(), market_structure_history=history)
    return result, trace


class HistoryPreparationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = reference_history_functions()

    def test_history_predicates_equal_legacy_on_valid_stale_gapped_and_malformed(self):
        base = {"15m": series(200, IV15, ENTRY), "1h": series(200, IV1H, ENTRY),
                "historyCoverageByTimeframeMs": {"15m": ENTRY, "1h": ENTRY}}
        cases = [base, None, {}, {**base, "historyCoverageByTimeframeMs": {}},
                 {**base, "15m": base["15m"][:-1]}, {**base, "1h": base["1h"][:2] + base["1h"][3:]},
                 {**base, "15m": [[0]]}, {**base, "1h": None}]
        malformed_later = copy.deepcopy(base["1h"])
        malformed_later[-1][6] = float("inf")
        cases.append({**base, "15m": [[0]], "1h": malformed_later})
        for history in cases:
            with self.subTest(history_type=type(history).__name__):
                prepared = main._PreparedObservationHistory(history, ENTRY)
                self.assertEqual(prepared.contiguous, self.old["_market_structure_history_contiguous_through"](history, ENTRY))
                self.assertEqual(prepared.covers, self.old["market_structure_history_covers"](history, ENTRY))
                self.assertEqual(main.market_structure_history_covers(history, ENTRY), prepared.covers)
        # A changed candle is observed by the next call; no cross-cutoff cache.
        base["15m"][-1][6] = ENTRY
        self.assertFalse(main._PreparedObservationHistory(base, ENTRY).contiguous)

    def test_research_fallback_preserves_errors_and_cutoff(self):
        history = {"15m": series(200, IV15, ENTRY), "1h": series(200, IV1H, ENTRY)}
        prepared = main._PreparedObservationHistory(history, ENTRY)
        self.assertEqual(prepared.research("research1h", prepared.closed["1h"]), history["1h"])
        history["research1h"] = None
        with self.assertRaises(TypeError):
            prepared.research("research1h", prepared.closed["1h"])

    def test_native_observations_and_fallback_requests_equal_reference(self):
        base = {"15m": series(210, IV15, ENTRY), "1h": series(210, IV1H, ENTRY),
                "historyCoverageByTimeframeMs": {"15m": ENTRY, "1h": ENTRY}}
        cases = [base, None, {**base, "historyCoverageByTimeframeMs": {}},
                 {**base, "15m": base["15m"][:3] + base["15m"][4:]},
                 {**base, "research1h": None}]
        for history in cases:
            before = copy.deepcopy(history)
            outputs = []
            for function in (self.old["build_post_entry_point_in_time_observation"], main.build_post_entry_point_in_time_observation):
                try:
                    outputs.append(observation_from_history(function, history))
                except Exception as error:
                    outputs.append((type(error).__name__, str(error)))
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(history, before)

    def test_valid_observation_prepares_each_primary_timeframe_once(self):
        data = {"15m": series(200, IV15, ENTRY), "1h": series(200, IV1H, ENTRY),
                "historyCoverageByTimeframeMs": {"15m": ENTRY, "1h": ENTRY}}
        with patch.object(main, "_closed_contiguous_history_view", wraps=main._closed_contiguous_history_view) as prepare:
            observation_from_history(main.build_post_entry_point_in_time_observation, data)
        self.assertEqual(prepare.call_count, 2)


if __name__ == "__main__":
    unittest.main()
