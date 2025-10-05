from __future__ import annotations

from datetime import datetime, UTC
from pathlib import Path
from typing import Iterable, Iterator, Dict, Any
import tracemalloc
import json

Event = Dict[str, Any]

# Transform stages (pure generators; constant memory)


def normalize(events: Iterable[Event]) -> Iterator[Event]:
    """Ensure standard fields and types; add defaults. Yields one-by-one."""
    for ev in events:
        yield {
            "ts": str(
                ev.get("ts") or datetime.now(UTC).isoformat().replace("+00:00", "Z")
            ),
            "source": ev.get("source"),
            "value": (float(ev["value"]) if ev.get("value") is not None else None),
        }


def filter_invalid(events: Iterable[Event]) -> Iterator[Event]:
    """Drop events with missing value. Still yields one-by-one."""
    for ev in events:
        if ev["value"] is not None:
            yield ev


def project(events: Iterable[Event]) -> Iterator[Event]:
    """Optionally reshape/select fields. Here we just pass through."""
    for ev in events:
        yield ev


# Sink (no-op)


def noop_sink(_ev: Event) -> None:
    """Intentionally does nothing. Replace with DB/MQ later if needed."""
    return


# Public API


def process_stream(events: Iterable[Event]) -> int:
    """Stream events through the pipeline and return the number processed.


    "Processed" means: events that passed normalize → filter_invalid → project
    and reached the sink. We keep **constant memory** (O(1)) by not storing
    anything—only a small integer counter.
    """
    processed = 0
    pipeline = project(filter_invalid(normalize(events)))
    for ev in pipeline:  # processed one-by-one; constant memory
        noop_sink(ev)
        processed += 1
    return processed


# Event generator from JSON file (JSON Lines for O(1) memory)


def jsonl_stream(path: Path) -> Iterator[Event]:
    """
    Yield dict objects from a JSON Lines file (one JSON object per line).
    This keeps **constant memory** because we parse line-by-line.
    """
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if isinstance(obj, dict):
                yield obj


def process_file(jsonl_path: str) -> None:
    """Convenience helper: read events from a JSONL file and run the pipeline."""
    return process_stream(jsonl_stream(Path(jsonl_path)))


def measure_peak_bytes(file_path: str) -> int:
    tracemalloc.start()
    print("Events: ", process_file(file_path))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(f"peak={peak/1024/1024:.3f} MiB")


if __name__ == "__main__":
    peak = measure_peak_bytes("data1.jsonl")
    peak = measure_peak_bytes("data2.jsonl")
    peak = measure_peak_bytes("data3.jsonl")
