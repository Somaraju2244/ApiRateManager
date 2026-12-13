"""All benchmark scripts write their section of one file: bench/results.json."""
import json
from pathlib import Path

FILE = Path(__file__).with_name("results.json")


def save(section: str, data):
    results = json.loads(FILE.read_text()) if FILE.exists() else {}
    results[section] = data
    FILE.write_text(json.dumps(results, indent=2) + "\n")
