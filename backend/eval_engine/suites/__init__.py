"""统一评测套件注册表。"""

from __future__ import annotations

from eval_engine.suites import (
    extraction_suite,
    harness_suite,
    knowledge_rag_suite,
    memory_conflict_suite,
    preference_suite,
    rag_suite,
    sensing_suite,
)

SUITE_RUNNERS = {
    "rag": rag_suite.run_rag_suite,
    "sensing": sensing_suite.run_sensing_suite,
    "harness": harness_suite.run_harness_suite,
    "extraction": extraction_suite.run_extraction_suite,
    "preference": preference_suite.run_preference_suite,
    "memory_conflict": memory_conflict_suite.run_memory_conflict_suite,
    "knowledge_rag": knowledge_rag_suite.run_knowledge_rag_suite,
}

__all__ = ["SUITE_RUNNERS"]
