"""Small deterministic Stage-4 collection summary helpers."""
from __future__ import annotations

from collections import Counter


def build_collection_summary(
    repository,
    feature_store,
    market_structure_store,
    *,
    counters: dict[str, int],
    request_counts: dict[str, int],
    scan_end_ms: int,
    tail_replay_until_ms: int | None,
) -> dict[str, object]:
    trackers = repository.all()
    rows = [feature_store.get(key) for key in feature_store.keys()]
    rows = [row for row in rows if row is not None]
    qualities = Counter(row.get("dataQuality") for row in rows)
    planned = sum(item.plan.planned_snapshot_count for item in trackers)
    summary = {
        "trackerCount": len(trackers),
        "completedTrackerCount": sum(item.status == "COMPLETED" for item in trackers),
        "incompleteTrackerCount": sum(item.status == "INCOMPLETE" for item in trackers),
        "activeTrackerCount": sum(item.status == "ACTIVE" for item in trackers),
        "plannedSnapshotCount": planned,
        "writtenSnapshotCount": len(rows),
        "completeSnapshotCount": qualities.get("COMPLETE", 0),
        "partialSnapshotCount": qualities.get("PARTIAL", 0),
        "timelineReuseCount": counters.get("timelineReuseCount", 0),
        "pointInTimeFetchCount": counters.get("pointInTimeFetchCount", 0),
        "observationCacheHitCount": counters.get("observationCacheHitCount", 0),
        "marketStructureRawRecordCount": len(market_structure_store),
        "requestCountsByFamily": dict(request_counts),
        "tailReplayRequired": tail_replay_until_ms is not None and tail_replay_until_ms > scan_end_ms,
        "tailReplayUntilMs": tail_replay_until_ms,
        "artifactBytes": {
            "featurePath": feature_store.size_bytes,
            "marketStructureRaw": market_structure_store.size_bytes,
        },
    }
    if "timelineEnrichmentFetchCount" in counters:
        summary["timelineEnrichmentFetchCount"] = counters[
            "timelineEnrichmentFetchCount"
        ]
    return summary
