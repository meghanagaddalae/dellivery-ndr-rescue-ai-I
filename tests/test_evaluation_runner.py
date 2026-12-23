"""Tests for the deterministic offline evaluation runner."""

import json
from pathlib import Path

import pytest

from evaluation.harness import (
    load_samples,
    run_benchmark,
)
from evaluation.report import write_benchmark_report
from evaluation.run import main


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DATASET = (
    PROJECT_ROOT
    / "evaluation"
    / "samples"
    / "synthetic_dialogues.json"
)


def test_synthetic_dataset_covers_required_languages_and_expected_behavior() -> None:
    samples = load_samples(SAMPLE_DATASET)

    assert {sample["language"] for sample in samples} == {
        "english",
        "hindi",
        "hinglish",
        "tamil",
    }
    for sample in samples:
        assert sample["expected_outcome"] is None or isinstance(
            sample["expected_outcome"],
            str,
        )
        assert len(sample["expected_states"]) == len(sample["turns"])
        assert sample["expected_final_state"]
        assert sample["expected_message_contains"]


def test_runner_reports_outcome_and_behavior_failures() -> None:
    sample = {
        "id": "expected-outcome-mismatch",
        "reason_code": "CUSTOMER_UNREACHABLE",
        "language": "english",
        "turns": ["Please re-attempt", "morning"],
        "expected_outcome": "rto_confirmed",
        "expected_states": ["collect_slot", "closed"],
        "expected_final_state": "closed",
        "expected_message_contains": ["morning is recorded"],
    }

    report = run_benchmark([sample], dataset_name="test")

    assert report["sample_count"] == 1
    assert report["outcome_accuracy"] == {
        "sample_count": 1,
        "correct": 0,
        "accuracy": 0.0,
    }
    assert report["failure_categories"]["outcome_mismatch"]["sample_ids"] == [
        "expected-outcome-mismatch"
    ]
    assert report["failure_categories"]["state_sequence_mismatch"]["count"] == 0
    assert report["execution"] == {
        "tms_requests": 0,
        "tms_writes": 0,
        "gemini_calls": 0,
    }


def test_runner_rejects_duplicate_ids_and_empty_datasets() -> None:
    sample = {
        "id": "duplicate",
        "reason_code": "CUSTOMER_UNREACHABLE",
        "language": "english",
        "turns": ["Please re-attempt", "morning"],
        "expected_outcome": "reattempt_scheduled",
        "expected_states": ["collect_slot", "closed"],
        "expected_final_state": "closed",
        "expected_message_contains": ["morning is recorded"],
    }

    with pytest.raises(ValueError, match="Duplicate evaluation sample id"):
        run_benchmark([sample, sample], dataset_name="test")
    with pytest.raises(ValueError, match="at least one sample"):
        run_benchmark([], dataset_name="empty")


def test_benchmark_report_is_machine_readable(tmp_path) -> None:
    sample = {
        "id": "write-report",
        "reason_code": "CUSTOMER_UNREACHABLE",
        "language": "english",
        "turns": ["Please re-attempt", "morning"],
        "expected_outcome": "reattempt_scheduled",
        "expected_states": ["collect_slot", "closed"],
        "expected_final_state": "closed",
        "expected_message_contains": ["morning is recorded"],
    }
    report = run_benchmark([sample], dataset_name="test")

    output = write_benchmark_report(report, tmp_path / "nested" / "report.json")

    assert output.exists()
    assert json.loads(output.read_text(encoding="utf-8")) == report


def test_cli_runner_writes_report_for_selected_dataset(tmp_path, capsys) -> None:
    output = tmp_path / "benchmark.json"

    exit_code = main([
        "--dataset",
        str(SAMPLE_DATASET),
        "--output",
        str(output),
    ])

    summary = json.loads(capsys.readouterr().out)
    persisted_report = json.loads(output.read_text(encoding="utf-8"))
    assert exit_code == 0
    assert summary["sample_count"] == len(load_samples(SAMPLE_DATASET))
    assert persisted_report["benchmark_type"] == "synthetic_offline_state_machine"
    assert summary["report_path"] == str(output)
