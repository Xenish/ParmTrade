from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .adapters import load_engine_input
from .config import MarketStructureConfig
from .engine import MarketStructureEngine
from .replay import replay_snapshots


def _get(data: dict[str, Any], *keys: str, default=None):
    for key in keys:
        if key in data:
            return data[key]
    return default


def _write_json(data: Any, output: str | None, *, pretty: bool = True) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2 if pretty else None, sort_keys=False)
    if output:
        Path(output).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Standalone Support/Resistance + Imbalance engine")
    sub = parser.add_subparsers(dest="command", required=True)

    analyze = sub.add_parser("analyze", help="Tek snapshot analiz et")
    analyze.add_argument("--input", required=True, help="JSON input dosyası")
    analyze.add_argument("--output", help="JSON output dosyası")
    analyze.add_argument("--compact", action="store_true", help="Indent kullanma")
    analyze.add_argument("--config", help="Opsiyonel engine config JSON")

    replay = sub.add_parser("replay", help="15m kapanışlarında temporal replay yap")
    replay.add_argument("--input", required=True, help="JSON input dosyası")
    replay.add_argument("--output", help="JSONL output dosyası")
    replay.add_argument("--start-ms", type=int)
    replay.add_argument("--end-ms", type=int)
    replay.add_argument("--events-only", action="store_true")
    replay.add_argument("--config", help="Opsiyonel engine config JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    data = load_engine_input(args.input)
    candles_15m = _get(data, "candles15m", "candles_15m", default=[])
    candles_1h = _get(data, "candles1h", "candles_1h", default=[])
    config = MarketStructureConfig()
    if getattr(args, "config", None):
        config = MarketStructureConfig.from_dict(load_engine_input(args.config))
    engine = MarketStructureEngine(config)

    if args.command == "analyze":
        analysis_time_ms = _get(data, "analysisTimeMs", "analysis_time_ms")
        if analysis_time_ms is None:
            raise ValueError("Input analysisTimeMs içermelidir.")
        reference_price = _get(data, "referencePrice", "reference_price")
        snapshot = engine.analyze(
            candles_15m=candles_15m,
            candles_1h=candles_1h,
            analysis_time_ms=int(analysis_time_ms),
            reference_price=None if reference_price is None else float(reference_price),
        ).to_dict()
        _write_json(snapshot, args.output, pretty=not args.compact)
        return 0

    records = replay_snapshots(
        engine=engine,
        candles_15m=candles_15m,
        candles_1h=candles_1h,
        start_time_ms=args.start_ms,
        end_time_ms=args.end_ms,
    )
    stream = sys.stdout if not args.output else Path(args.output).open("w", encoding="utf-8")
    try:
        for record in records:
            payload = {
                "analysisTimeMs": record["analysisTimeMs"],
                "events": record["events"],
            } if args.events_only else record
            stream.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    finally:
        if stream is not sys.stdout:
            stream.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
