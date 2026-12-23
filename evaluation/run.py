"""Command-line runner for the offline synthetic dialogue benchmark."""

import argparse
import json
from pathlib import Path

from evaluation.harness import load_samples, run_benchmark
from evaluation.report import write_benchmark_report


EVALUATION_DIR = Path(__file__).resolve().parent
DEFAULT_DATASET = EVALUATION_DIR / "samples" / "synthetic_dialogues.json"
DEFAULT_REPORT = EVALUATION_DIR / "reports" / "synthetic_dialogues_report.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the synthetic offline NDR conversation benchmark."
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET,
        help="JSON dataset path",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_REPORT,
        help="Machine-readable JSON report output path",
    )
    args = parser.parse_args(argv)

    samples = load_samples(args.dataset)
    report = run_benchmark(samples, dataset_name=args.dataset.stem)
    output_path = write_benchmark_report(report, args.output)
    print(json.dumps({
        "report_path": str(output_path),
        "sample_count": report["sample_count"],
        "outcome_accuracy": report["outcome_accuracy"],
        "behavior_accuracy_percent": report["behavior_accuracy_percent"],
        "failed_samples": report["failed_samples"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
