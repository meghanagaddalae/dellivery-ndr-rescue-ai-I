"""Tests for evaluation utilities."""

import json

import pytest

from evaluation.harness import calculate_accuracy, estimate_ai_cost, load_samples


def test_calculate_accuracy() -> None:
    result = calculate_accuracy(
        ["reattempt", "rto", "address"],
        ["reattempt", "address", "address"],
    )

    assert result["sample_count"] == 3
    assert result["correct"] == 2
    assert result["accuracy"] == 66.67


def test_load_json_samples(tmp_path) -> None:
    source = tmp_path / "samples.json"
    source.write_text(
        json.dumps([{"input": "hello", "expected": "reattempt"}]),
        encoding="utf-8",
    )

    assert load_samples(source)[0]["expected"] == "reattempt"


def test_cost_estimation() -> None:
    result = estimate_ai_cost(
        ai_calls=100,
        cost_per_call_usd=0.002,
        rescued_shipments=25,
    )

    assert result["total_cost_usd"] == 0.2
    assert result["cost_per_rescued_shipment_usd"] == 0.008


def test_mismatched_accuracy_inputs_fail() -> None:
    with pytest.raises(ValueError):
        calculate_accuracy(["reattempt"], [])
