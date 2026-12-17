import re
from collections.abc import Mapping


def _class_range(code: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"IT(\d{1,2})(?:-(\d{1,2}))?", code)
    if match is None:
        return None
    lower = int(match[1])
    upper = int(match[2]) if match[2] is not None else lower
    return (lower, upper) if upper >= lower else None


def tolerance_rule(code: str, rules: Mapping[str, float]) -> str | None:
    classes = _class_range(code)
    if classes is None:
        return None
    if code in rules:
        return code
    lower, upper = classes
    candidates: list[tuple[int, float, str]] = []
    for key, multiplier in rules.items():
        bounds = _class_range(key)
        if bounds is not None and bounds[0] <= lower <= upper <= bounds[1]:
            candidates.append((bounds[1] - bounds[0], -multiplier, key))
    return min(candidates)[2] if candidates else None
