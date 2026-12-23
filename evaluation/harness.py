"""Offline synthetic conversation benchmark utilities."""

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from app.agent.safety import detect_language
from app.agent.state_machine import ConversationStateMachine


SUPPORTED_LANGUAGES = {"english", "hindi", "hinglish", "tamil"}
NO_OUTCOME = "no_outcome"
FAILURE_CATEGORIES = (
    "outcome_mismatch",
    "state_sequence_mismatch",
    "final_state_mismatch",
    "required_reply_missing",
    "turns_after_terminal_outcome",
)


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


def _validate_sample(sample: Any, index: int) -> None:
    prefix = f"Evaluation sample at index {index}"
    if not isinstance(sample, dict):
        raise ValueError(f"{prefix} must be an object")

    required_fields = {
        "id",
        "reason_code",
        "language",
        "turns",
        "expected_outcome",
        "expected_states",
        "expected_final_state",
        "expected_message_contains",
    }
    missing = required_fields.difference(sample)
    if missing:
        raise ValueError(
            f"{prefix} is missing fields: {', '.join(sorted(missing))}"
        )
    if not isinstance(sample["id"], str) or not sample["id"].strip():
        raise ValueError(f"{prefix} id must be a non-empty string")
    if not isinstance(sample["reason_code"], str) or not sample["reason_code"].strip():
        raise ValueError(f"{prefix} reason_code must be a non-empty string")
    if sample["language"] not in SUPPORTED_LANGUAGES:
        raise ValueError(
            f"{prefix} language must be one of "
            f"{', '.join(sorted(SUPPORTED_LANGUAGES))}"
        )
    if not isinstance(sample["turns"], list) or not sample["turns"]:
        raise ValueError(f"{prefix} turns must be a non-empty list")
    if not all(isinstance(turn, str) for turn in sample["turns"]):
        raise ValueError(f"{prefix} turns must contain only strings")

    expected_outcome = sample["expected_outcome"]
    if expected_outcome is not None and not isinstance(expected_outcome, str):
        raise ValueError(f"{prefix} expected_outcome must be a string or null")
    if isinstance(expected_outcome, str) and not expected_outcome.strip():
        raise ValueError(f"{prefix} expected_outcome must not be blank")
    if (
        not isinstance(sample["expected_states"], list)
        or len(sample["expected_states"]) != len(sample["turns"])
        or not all(isinstance(state, str) for state in sample["expected_states"])
    ):
        raise ValueError(
            f"{prefix} expected_states must contain one state per customer turn"
        )
    if not isinstance(sample["expected_final_state"], str):
        raise ValueError(f"{prefix} expected_final_state must be a string")
    if (
        not isinstance(sample["expected_message_contains"], list)
        or not all(
            isinstance(text, str) and text
            for text in sample["expected_message_contains"]
        )
    ):
        raise ValueError(
            f"{prefix} expected_message_contains must be a list of non-empty strings"
        )


def evaluate_sample(sample: dict[str, Any]) -> dict[str, Any]:
    """Replay one synthetic dialogue through the deterministic agent state machine."""

    _validate_sample(sample, 0)
    machine = ConversationStateMachine()
    language = sample["language"]
    result = machine.start(sample["reason_code"], language)
    state = result.state
    context: dict[str, Any] = {}
    messages = list(result.messages)
    states: list[str] = []
    outcome_type: str | None = None
    failures: list[str] = []

    for turn_index, text in enumerate(sample["turns"]):
        detected_language = detect_language(text)
        if detected_language in {"hindi", "hinglish", "tamil"}:
            language = detected_language

        result = machine.process(
            reason_code=sample["reason_code"],
            language=language,
            state=state,
            text=text,
            context=context,
        )
        language = result.language
        state = result.state
        states.append(state)
        messages.extend(result.messages)
        if result.outcome_data is not None:
            context.update(result.outcome_data)
        if result.outcome_type is not None:
            outcome_type = result.outcome_type
            if turn_index < len(sample["turns"]) - 1:
                failures.append("turns_after_terminal_outcome")
                break

    expected_outcome = sample["expected_outcome"]
    if outcome_type != expected_outcome:
        failures.append("outcome_mismatch")
    if states != sample["expected_states"]:
        failures.append("state_sequence_mismatch")
    if state != sample["expected_final_state"]:
        failures.append("final_state_mismatch")

    replies = "\n".join(messages).casefold()
    missing_replies = [
        expected
        for expected in sample["expected_message_contains"]
        if expected.casefold() not in replies
    ]
    if missing_replies:
        failures.append("required_reply_missing")

    return {
        "sample_id": sample["id"],
        "language": sample["language"],
        "turns": sample["turns"],
        "expected_outcome": expected_outcome,
        "actual_outcome": outcome_type,
        "expected_states": sample["expected_states"],
        "actual_states": states,
        "expected_final_state": sample["expected_final_state"],
        "actual_final_state": state,
        "missing_expected_replies": missing_replies,
        "agent_messages": messages,
        "failure_categories": failures,
        "passed": not failures,
    }


def run_benchmark(
    samples: list[dict[str, Any]],
    *,
    dataset_name: str,
) -> dict[str, Any]:
    """Evaluate synthetic samples without invoking TMS or Gemini integrations."""

    if not samples:
        raise ValueError("Evaluation dataset must contain at least one sample")

    sample_ids: set[str] = set()
    for index, sample in enumerate(samples):
        _validate_sample(sample, index)
        sample_id = sample["id"]
        if sample_id in sample_ids:
            raise ValueError(f"Duplicate evaluation sample id: {sample_id}")
        sample_ids.add(sample_id)

    results = [evaluate_sample(sample) for sample in samples]
    outcome_accuracy = calculate_accuracy(
        [
            sample["expected_outcome"] or NO_OUTCOME
            for sample in samples
        ],
        [
            result["actual_outcome"] or NO_OUTCOME
            for result in results
        ],
    )
    passed_behaviors = sum(result["passed"] for result in results)
    behavior_accuracy = round(passed_behaviors / len(results) * 100, 2)
    failure_samples: dict[str, list[str]] = defaultdict(list)
    outcome_distribution = Counter(
        result["actual_outcome"] or NO_OUTCOME
        for result in results
    )
    for result in results:
        for category in result["failure_categories"]:
            failure_samples[category].append(result["sample_id"])

    return {
        "benchmark_type": "synthetic_offline_state_machine",
        "dataset_name": dataset_name,
        "performance_scope": (
            "Synthetic benchmark of the deterministic conversation state machine; "
            "not a measurement of production or real-world performance."
        ),
        "execution": {
            "tms_requests": 0,
            "tms_writes": 0,
            "gemini_calls": 0,
        },
        "sample_count": len(results),
        "outcome_accuracy": outcome_accuracy,
        "behavior_accuracy_percent": behavior_accuracy,
        "passed_samples": passed_behaviors,
        "failed_samples": len(results) - passed_behaviors,
        "failure_categories": {
            category: {
                "count": len(failure_samples[category]),
                "sample_ids": failure_samples[category],
            }
            for category in FAILURE_CATEGORIES
        },
        "actual_outcome_distribution": dict(sorted(outcome_distribution.items())),
        "samples": results,
    }
