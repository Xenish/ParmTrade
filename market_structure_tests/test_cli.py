import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from market_structure.cli import main

from helpers import candle


class CliTest(unittest.TestCase):
    def test_analyze_command_outputs_json(self):
        tf15 = [candle(i).to_dict() for i in range(20)]
        tf1h = [candle(i, interval_ms=3_600_000).to_dict() for i in range(20)]
        analysis_time = tf15[-1]["close_time_ms"] + 1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps({"analysisTimeMs": analysis_time, "candles15m": tf15, "candles1h": tf1h}), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(["analyze", "--input", str(path), "--compact"])
            self.assertEqual(code, 0)
            payload = json.loads(output.getvalue())
            self.assertEqual(payload["analysisTimeMs"], analysis_time)


if __name__ == "__main__":
    unittest.main()
