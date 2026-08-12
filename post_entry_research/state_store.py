"""Atomic persistent state store for Stage-3 post-entry trackers."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .config import DEFAULT_POST_ENTRY_CONFIG, PostEntryConfig, post_entry_config_hash
from .tracker import PostEntryTrackerRepository, PostEntryTrackerState
from .version import POST_ENTRY_ENGINE_VERSION, POST_ENTRY_SCHEMA_VERSION


class PostEntryStateError(RuntimeError):
    pass


class PostEntryStateCorruptionError(PostEntryStateError):
    pass


class PostEntryStateConfigMismatch(PostEntryStateError):
    pass


class PostEntryStateVersionMismatch(PostEntryStateError):
    pass


def build_tracker_state_payload(repository: PostEntryTrackerRepository) -> dict[str, object]:
    if not isinstance(repository, PostEntryTrackerRepository):
        raise TypeError("repository PostEntryTrackerRepository olmalıdır.")
    return {
        "schemaVersion": POST_ENTRY_SCHEMA_VERSION,
        "engineVersion": POST_ENTRY_ENGINE_VERSION,
        "configHash": repository.config_hash,
        "trackers": {
            tracker.lifecycle_id: tracker.to_dict()
            for tracker in repository.all()
        },
    }


def serialize_tracker_state(repository: PostEntryTrackerRepository) -> str:
    return json.dumps(
        build_tracker_state_payload(repository),
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
    ) + "\n"


class PostEntryTrackerStateStore:
    def __init__(
        self,
        path: str | Path,
        config: PostEntryConfig = DEFAULT_POST_ENTRY_CONFIG,
    ) -> None:
        self.path = Path(path)
        if not isinstance(config, PostEntryConfig):
            raise TypeError("config PostEntryConfig olmalıdır.")
        self.config = config
        self.config_hash = post_entry_config_hash(config)

    def load(self) -> PostEntryTrackerRepository:
        if not self.path.exists():
            return PostEntryTrackerRepository(self.config)
        try:
            raw = self.path.read_text(encoding="utf-8")
            payload = json.loads(raw)
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise PostEntryStateCorruptionError(
                f"Post-entry tracker state okunamadı: {error}"
            ) from error
        if not isinstance(payload, dict):
            raise PostEntryStateCorruptionError("Post-entry tracker state root dict olmalıdır.")
        allowed = {"schemaVersion", "engineVersion", "configHash", "trackers"}
        if set(payload) != allowed:
            raise PostEntryStateCorruptionError("Post-entry tracker state top-level contract bozuk.")
        if payload.get("schemaVersion") != POST_ENTRY_SCHEMA_VERSION:
            raise PostEntryStateVersionMismatch("Post-entry tracker schemaVersion uyuşmuyor.")
        if payload.get("engineVersion") != POST_ENTRY_ENGINE_VERSION:
            raise PostEntryStateVersionMismatch("Post-entry tracker engineVersion uyuşmuyor.")
        if payload.get("configHash") != self.config_hash:
            raise PostEntryStateConfigMismatch("Post-entry tracker configHash uyuşmuyor.")
        trackers_payload = payload.get("trackers")
        if not isinstance(trackers_payload, dict):
            raise PostEntryStateCorruptionError("trackers mapping olmalıdır.")
        trackers = []
        try:
            for lifecycle_id in sorted(trackers_payload):
                tracker_payload = trackers_payload[lifecycle_id]
                if not isinstance(tracker_payload, dict):
                    raise TypeError("tracker entry dict olmalıdır.")
                if tracker_payload.get("lifecycleId") != lifecycle_id:
                    raise ValueError("tracker mapping key lifecycleId ile uyuşmuyor.")
                trackers.append(PostEntryTrackerState.from_dict(tracker_payload, self.config))
            return PostEntryTrackerRepository(self.config, trackers)
        except (TypeError, ValueError) as error:
            raise PostEntryStateCorruptionError(str(error)) from error

    def save(self, repository: PostEntryTrackerRepository) -> bool:
        if not self.config.enabled:
            return False
        if repository.config != self.config:
            raise PostEntryStateConfigMismatch("Repository config state-store config ile uyuşmuyor.")
        payload = serialize_tracker_state(repository).encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_name(self.path.name + ".tmp")
        try:
            with temp_path.open("wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            try:
                directory_fd = os.open(str(self.path.parent), os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                # File fsync + atomic replace is the core guarantee; directory fsync
                # is best-effort across platforms/filesystems.
                pass
            return True
        except Exception:
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass
            raise
