"""Deterministic check: every price-like figure in the answer must appear in a tool result (or in the question).

This does not judge whether the wording is right; it catches the worst failure, a made-up number. Small whole numbers
(counts like "3 markets") and years/dates are ignored unless they carry a currency or percent sign.
"""
import re

_NUM = re.compile(r"(?<![\w.])([$₹€]?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*(%?)")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b(?:19|20)\d{2}\b")


def numbers_in(obj) -> list[float]:
    """All numbers inside a tool result (nested dicts/lists), plus fractions as percentages."""
    out: list[float] = []

    def walk(o):
        if isinstance(o, bool):
            return
        if isinstance(o, (int, float)):
            out.append(float(o))
            if isinstance(o, float) and -1.5 <= o <= 1.5:
                out.append(round(o * 100, 6))  # 0.62 may be quoted as 62%
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
        elif isinstance(o, str):
            for m in _NUM.finditer(_DATE.sub(" ", o)):
                out.append(float((m.group(2) + (m.group(3) or "")).replace(",", "")))

    walk(obj)
    return out


def claims(text: str) -> list[tuple[str, float, int]]:
    """(as written, value, decimals shown) for figures that need checking."""
    found = []
    for m in _NUM.finditer(_DATE.sub(" ", text)):
        sign, whole, frac, pct = m.groups()
        value = float((whole + (frac or "")).replace(",", ""))
        decimals = len(frac) - 1 if frac else 0
        if not (sign or pct or frac or value > 10):
            continue
        found.append((m.group(0).strip(), value, decimals))
    return found


def unverified(answer: str, facts: list[float], question: str = "") -> list[str]:
    allowed = facts + numbers_in(question)
    bad = []
    for written, value, d in claims(answer):
        tol = 0.5 * 10 ** (-d) + 1e-9
        if not any(abs(abs(f) - value) <= tol or (abs(f) > 0 and abs(abs(f) - value) / abs(f) <= 0.0006) for f in allowed):
            bad.append(written)
    return list(dict.fromkeys(bad))
