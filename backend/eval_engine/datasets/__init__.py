"""评测数据集统一加载入口（同时支持 `.json` 与 `.jsonl` 黄金数据集）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from eval_engine.schemas import SUITE_DATASET_NAMES, SUPPORTED_SUITES

DATASETS_DIR = Path(__file__).resolve().parent


def dataset_path(suite: str) -> Path:
    if suite not in SUPPORTED_SUITES:
        raise ValueError(f"未知评测套件: {suite}，可选: {', '.join(SUPPORTED_SUITES)}")
    json_path = DATASETS_DIR / f"{suite}.json"
    if json_path.exists():
        return json_path
    jsonl_path = DATASETS_DIR / f"{suite}.jsonl"
    if jsonl_path.exists():
        return jsonl_path
    return json_path


def load_dataset(suite: str, path: Path | None = None) -> dict[str, Any]:
    target = path or dataset_path(suite)
    if target.suffix == ".jsonl":
        cases = [
            json.loads(line)
            for line in target.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        return {
            "version": "v1.2.0",
            "dataset_name": SUITE_DATASET_NAMES.get(suite, suite),
            "cases": cases,
        }
    return json.loads(target.read_text(encoding="utf-8"))


__all__ = ["DATASETS_DIR", "dataset_path", "load_dataset"]
