from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


ROOT = Path(__file__).resolve().parents[1]


def load_config(name: str) -> dict[str, Any]:
    if name not in {"baseline", "candidate"}:
        raise ValueError("Config must be 'baseline' or 'candidate'")
    path = ROOT / "configs" / f"{name}.yaml"
    with path.open("r", encoding="utf-8") as file:
        loaded = yaml.safe_load(file)
    if not isinstance(loaded, dict) or "version" not in loaded:
        raise ValueError(f"Invalid config: {path}")
    return loaded
