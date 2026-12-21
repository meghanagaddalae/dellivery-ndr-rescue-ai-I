"""Evaluation harness for optional 300-sample conversation datasets."""

import csv
import json
from pathlib import Path
from typing import Iterable


def load_samples(path: str | Path) -> list[dict]:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"Evaluation dataset not found: {source}")

    if source.suffix.lower() == ".json":
        with source.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, list):
            raise ValueError("JSON evaluation dataset must be a list")
        return payload

    if source.suffix.lower() == ".csv":
        with source.open("r", encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    raise ValueError("Evaluation dataset must be JSON or CSV")


def calculate_accuracy(
    expected_outcomes: Iterable[str],
    actual_outcomes: Iterable[str],
) -> dict:
    expected = list(expected_outcomes)
    actual = list(actual_outcomes)
    if len(expected) != len(actual):
        raise ValueError("Expected and actual outcome lists must have equal lengths")

    if not expected:
        return {
            "sample_count": 0,
            "correct": 0,
            "accuracy": 0.0,
        }

    correct = sum(
        expected_outcome == actual_outcome
        for expected_outcome, actual_outcome in zip(expected, actual)
    )
    return {
        "sample_count": len(expected),
        "correct": correct,
        "accuracy": round(correct / len(expected) * 100, 2),
    }


def estimate_ai_cost(
    ai_calls: int,
    cost_per_call_usd: float,
    rescued_shipments: int,
) -> dict:
    total_cost = ai_calls * cost_per_call_usd
    cost_per_rescued = (
        total_cost / rescued_shipments
        if rescued_shipments
        else 0.0
    )
    return {
        "ai_calls": ai_calls,
        "total_cost_usd": round(total_cost, 6),
        "cost_per_rescued_shipment_usd": round(cost_per_rescued, 6),
    }
