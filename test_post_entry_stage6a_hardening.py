import copy
import json
import math
import tempfile
import unittest
from pathlib import Path

from post_entry_research.future_label_config import (
    DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG,
    PostEntryFutureLabelConfig,
    PostEntryFutureLabelSourceScheduleMismatch,
    validate_future_label_source_schedule,
)
from post_entry_research.future_labels import (
    build_post_entry_future_label_rows,
    load_and_validate_stage6_outputs,
    run_post_entry_future_label_pass,
)
from post_entry_stage6_test_helpers import copy_run_inputs, load_sources


class Stage6ASourceScheduleBindingTest(unittest.TestCase):
    def test_default_15m_240m_source_schedule_passes(self):
        validate_future_label_source_schedule(DEFAULT_POST_ENTRY_FUTURE_LABEL_CONFIG)
        features, derived = load_sources()
        rows = build_post_entry_future_label_rows(features, derived)
        self.assertEqual(len(rows), 17)

    def test_interval_30m_rejected_against_15m_source(self):
        config = PostEntryFutureLabelConfig(
            interval_minutes=30,
            tracked_horizon_minutes=240,
            horizons_minutes=(30, 60, 120, 240),
        )
        features, derived = load_sources()
        with self.assertRaises(PostEntryFutureLabelSourceScheduleMismatch):
            build_post_entry_future_label_rows(features, derived, config=config)

    def test_interval_60m_rejected_against_15m_source(self):
        config = PostEntryFutureLabelConfig(
            interval_minutes=60,
            tracked_horizon_minutes=240,
            horizons_minutes=(60, 120, 240),
        )
        features, derived = load_sources()
        with self.assertRaises(PostEntryFutureLabelSourceScheduleMismatch):
            build_post_entry_future_label_rows(features, derived, config=config)

    def test_tracked_horizon_480m_rejected_against_240m_source(self):
        config = PostEntryFutureLabelConfig(
            interval_minutes=15,
            tracked_horizon_minutes=480,
        )
        features, derived = load_sources()
        with self.assertRaises(PostEntryFutureLabelSourceScheduleMismatch):
            build_post_entry_future_label_rows(features, derived, config=config)

    def test_tracked_horizon_120m_rejected_against_240m_source(self):
        config = PostEntryFutureLabelConfig(
            interval_minutes=15,
            tracked_horizon_minutes=120,
            horizons_minutes=(15, 30, 60, 120),
        )
        features, derived = load_sources()
        with self.assertRaises(PostEntryFutureLabelSourceScheduleMismatch):
            build_post_entry_future_label_rows(features, derived, config=config)


class Stage6AThresholdFiniteConfigTest(unittest.TestCase):
    def test_non_finite_and_non_positive_thresholds_rejected_at_constructor(self):
        for bad in (float("nan"), float("inf"), float("-inf"), 0.0, -1.0):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValueError):
                    PostEntryFutureLabelConfig(thresholds_pct=(1.0, bad))


class Stage6ASummaryReconstructionTest(unittest.TestCase):
    def _prepared_run(self, td: str) -> tuple[Path, dict]:
        copy_run_inputs(td)
        run_post_entry_future_label_pass(run_dir=td)
        run_dir = Path(td)
        summary_path = run_dir / "post_entry_future_labels_summary.json"
        return summary_path, json.loads(summary_path.read_text(encoding="utf-8"))

    def test_summary_family_complete_partial_counts_sum_to_label_count(self):
        with tempfile.TemporaryDirectory() as td:
            _, summary = self._prepared_run(td)
            total = summary["labelRowCount"]
            for complete_key, partial_key in (
                ("remainingPathCompleteCount", "remainingPathPartialCount"),
                ("peakLabelCompleteCount", "peakLabelPartialCount"),
                ("troughLabelCompleteCount", "troughLabelPartialCount"),
                ("givebackLabelCompleteCount", "givebackLabelPartialCount"),
            ):
                self.assertEqual(summary[complete_key] + summary[partial_key], total)

    def test_mutated_summary_counters_rejected_against_durable_rows(self):
        mutations = (
            ("fixed15", lambda s: s["fixedHorizonAvailability"].__setitem__("15m", s["fixedHorizonAvailability"]["15m"] + 1)),
            ("remainingComplete", lambda s: s.__setitem__("remainingPathCompleteCount", s["remainingPathCompleteCount"] + 1)),
            ("peakComplete", lambda s: s.__setitem__("peakLabelCompleteCount", s["peakLabelCompleteCount"] + 1)),
            ("troughPartial", lambda s: s.__setitem__("troughLabelPartialCount", s["troughLabelPartialCount"] + 1)),
            ("givebackPartial", lambda s: s.__setitem__("givebackLabelPartialCount", s["givebackLabelPartialCount"] + 1)),
        )
        for name, mutate in mutations:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                summary_path, summary = self._prepared_run(td)
                mutate(summary)
                summary_path.write_text(
                    json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                    encoding="utf-8",
                )
                with self.assertRaises(Exception):
                    load_and_validate_stage6_outputs(run_dir=td)


if __name__ == "__main__":
    unittest.main()
