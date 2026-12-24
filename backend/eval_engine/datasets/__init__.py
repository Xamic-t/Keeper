"""评测数据集统一加载入口。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from eval_engine.schemas import SUPPORTED_SUITES

DATASETS_DIR = Path(__file__).resolve().parent


def dataset_path(suite: str) -> Path:
    if suite not in SUPPORTED_SUITES:
        raise ValueError(f"未知评测套件: {suite}，可选: {', '.join(SUPPORTED_SUITES)}")
    return DATASETS_DIR / f"{suite}.json"


def load_dataset(suite: str, path: Path | None = None) -> dict[str, Any]:
    target = path or dataset_path(suite)
    return json.loads(target.read_text(encoding="utf-8"))


__all__ = ["DATASETS_DIR", "dataset_path", "load_dataset"]
