from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_engine_input(path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Engine input JSON object olmalıdır.")
    return data
