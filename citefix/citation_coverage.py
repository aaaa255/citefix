"""Audit visibly numbered citations against the claim/reference pairs actually sent to the judge."""

import re
import unicodedata

_PART = r"\d{1,3}(?:\s*[-‐‑–—−－]\s*\d{1,3})?"
_MARKER = re.compile(rf"[\[［]\s*({_PART}(?:\s*[,;，；、]\s*{_PART})*)\s*[\]］]")
_LABEL = re.compile(r"^(?:\[(\d{1,3})\]|\((\d{1,3})\)|(\d{1,3})[.)])\s+")


def _positions(references: list[str]) -> dict[int, int]:
    numbers: dict[int, int] = {}
    ambiguous = set()
    for index, reference in enumerate(references, 1):
        label = _LABEL.match(unicodedata.normalize("NFKC", reference.strip()))
        number = int(next(group for group in label.groups() if group)) if label else index
        if number in numbers:
            ambiguous.add(number)
        numbers[number] = index
    return {number: index for number, index in numbers.items() if number not in ambiguous}


def unchecked_numbers(body: str, references: list[str], checks: list[tuple[int, dict, int]]) -> list[int]:
    """One label per unchecked occurrence, including repeated citations of the same entry."""
    positions = _positions(references)
    remaining = {}
    for marker in _MARKER.finditer(body):
        for part in re.split(r"[,;、]", unicodedata.normalize("NFKC", marker[1])):
            ends = [int(n) for n in re.findall(r"\d+", part)]
            for label, index in positions.items():
                if ends[0] <= label <= ends[-1]:
                    remaining[(marker.start(), marker.end(), label)] = index
    if not remaining:
        return []

    for _, citation, index in checks:
        words = citation["sentence"].split()
        if not words:
            continue
        pattern = r"\s+".join(re.escape(word) for word in words)
        for match in re.finditer(pattern, body, re.IGNORECASE):
            occurrence = next((span for span, ref in remaining.items()
                               if ref == index and match.start() <= span[0] and span[1] <= match.end()), None)
            if occurrence is not None:
                del remaining[occurrence]
                break
    return [label for _, _, label in remaining]
