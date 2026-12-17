import math
from collections import Counter
from collections.abc import Iterable
from typing import Protocol

FULL_TARGET_SECONDS = 4.5


class TimedSample(Protocol):
    @property
    def seconds(self) -> float: ...

    @property
    def status(self) -> str: ...


def p95_seconds(values: Iterable[float]) -> float | None:
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1] if ordered else None


def summarize(samples: Iterable[TimedSample]) -> dict[str, object]:
    entries = list(samples)
    counts = Counter(sample.status for sample in entries)
    return {
        "samples": len(entries),
        "status_counts": dict(sorted(counts.items())),
        "p95_success_seconds": p95_seconds(
            sample.seconds for sample in entries if sample.status == "ok"
        ),
    }
