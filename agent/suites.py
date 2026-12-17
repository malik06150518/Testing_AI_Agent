"""Saved suites, and the baseline of results that regression runs are compared with."""
import json
from datetime import date
from pathlib import Path

from agent.models import Suite

SUITES = Path(__file__).resolve().parent.parent / "suites"


def load_suites(folder=SUITES):
    return [(path.name.removesuffix(".suite.json"), Suite.load(path))
            for path in sorted(Path(folder).glob("*.suite.json"))]


def load_baseline(folder=SUITES):
    path = Path(folder) / "baseline.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def update_baseline(statuses, folder=SUITES):
    results = {**load_baseline(folder).get("results", {}), **statuses}
    (Path(folder) / "baseline.json").write_text(
        json.dumps({"date": date.today().isoformat(), "results": dict(sorted(results.items()))}, indent=2) + "\n",
        encoding="utf-8")


def compare(baseline, key, status):
    known = baseline.get("results", {}).get(key)
    if status == "passed":
        return "fixed since the baseline" if known and known != "passed" else ""
    if known == "passed":
        return f"REGRESSION: passed in the baseline of {baseline['date']}"
    return "already failing in the baseline" if known else "not in the baseline"
