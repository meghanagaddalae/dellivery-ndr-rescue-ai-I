"""Generate a basic evaluation report."""

import json
from pathlib import Path


def write_report(
    accuracy: dict,
    ai_cost: dict,
    output_path: str | Path,
) -> Path:
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps({
            "accuracy": accuracy,
            "estimated_ai_cost": ai_cost,
        }, indent=2),
        encoding="utf-8",
    )
    return target
