"""Fresher eligibility: who a posting says can apply, and whether a user is ruled out.

Campus and fresher postings in India often say "2025 / 2026 batch only", "minimum 7 CGPA"
or "B.Tech / MCA only". We read that from the posting and compare it with what the user
told us (graduation year, degree, CGPA).

The rule is lenient on purpose: a job is skipped only when the posting clearly rules the
user out. Anything we can't read, and anything the user skipped, passes.
See docs/prd/eligibility-filter.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from .models import Job, User

# ---------------------------------------------------------------- user choices

BATCH_CHOICES = [2022, 2023, 2024, 2025, 2026, 2027, 2028]

# key -> (button label, degree groups this person can apply with)
DEGREES: dict[str, tuple[str, frozenset[str]]] = {
    "btech": ("B.Tech / B.E.", frozenset({"btech"})),
    "mtech": ("M.Tech / M.E.", frozenset({"mtech", "btech"})),
    "bsc": ("B.Sc / BCA", frozenset({"bsc", "bca"})),
    "mca": ("MCA / M.Sc", frozenset({"mca", "msc", "bsc", "bca"})),
    "bcom": ("B.Com / BBA / BA", frozenset({"bcom", "bba"})),
    "mba": ("MBA / PGDM", frozenset({"mba", "btech", "bsc", "bca", "bcom", "bba"})),
    "other": ("Other", frozenset()),  # never filtered on degree
}

# key -> (button label, stored value). We store the top of the range so nobody is hidden
# from a job they might qualify for (a "7 to 7.9" person still sees "7.5 CGPA" jobs).
CGPA_CHOICES: dict[str, tuple[str, float]] = {
    "9": ("9 or more", 10.0),
    "8": ("8 to 8.9", 8.9),
    "7": ("7 to 7.9", 7.9),
    "6": ("6 to 6.9", 6.9),
    "5": ("Under 6", 5.9),
}


def cgpa_label(value: float | None) -> str | None:
    for label, v in CGPA_CHOICES.values():
        if value is not None and abs(v - value) < 0.01:
            return label
    return None if value is None else f"{value:g}"


def degree_label(key: str | None) -> str | None:
    return DEGREES[key][0] if key in DEGREES else None


# ---------------------------------------------------------------- reading postings

@dataclass(frozen=True)
class Eligibility:
    batches: frozenset[int] = field(default_factory=frozenset)
    min_cgpa: float | None = None
    min_pct: float | None = None
    degrees: frozenset[str] = field(default_factory=frozenset)

    def __bool__(self) -> bool:
        return bool(self.batches or self.min_cgpa or self.min_pct or self.degrees)


_YEAR = r"20[12]\d"
_SEP = r"\s*(?:/|,|&|\band\b|\bor\b|\bto\b|-|–|—)\s*"
_YEARS = rf"({_YEAR}(?:{_SEP}{_YEAR})*)"
_BATCH_WORDS = (r"batch(?:es)?|graduates?|grads|pass[\s-]?outs?|passouts?|passing[\s-]?out|"
                r"graduating|freshers?")
# Words allowed between the years and "batch": "2025 and 2026 B.Tech / MCA batch"
_FILLER = (r"(?:b\.?\s?tech|b\.?\s?e\.?|m\.?\s?tech|mca|mba|bca|b\.?\s?sc|m\.?\s?sc|engineering|cse|it|ug|pg|"
           r"undergraduate|postgraduate|degree|college|campus|/|&|,|and|or)")
# "2025 and 2026 B.Tech batch", "2026 graduates"
_YEARS_THEN_WORD = re.compile(rf"(?<!\d){_YEARS}(?:\s*{_FILLER}){{0,4}}\s*(?:{_BATCH_WORDS})\b")
# "batch of 2026", "graduating in 2025", "year of passing: 2024 / 2025", "class of 2026"
_WORD_THEN_YEARS = re.compile(
    r"(?:batch(?:es)?(?:\s+of)?|class of|graduat(?:ing|ed|ion)(?:\s+year)?(?:\s+(?:in|by|of))?|"
    r"graduates of|pass(?:ed|ing)?[\s-]?out(?:\s+(?:in|of|year))?|passout(?:\s+year)?|"
    r"year of (?:passing|graduation)|yop)\s*[:\-–(]?\s*" + _YEARS + r"(?!\d)")

_CGPA_AFTER = re.compile(r"(?<![\d.])(\d{1,2}(?:\.\d{1,2})?)\s*(?:\+|/\s*10)?\s*(?:and above|or above|or more|& above)?"
                         r"\s*(?:/\s*10\s*)?(?:cgpa|cpi|gpa|sgpa)\b")
_CGPA_BEFORE = re.compile(r"\b(?:cgpa|cpi|gpa)\b\s*(?:of|:|>=|≥|>|above|minimum|min\.?|at\s*least|atleast|"
                          r"should be|must be|not less than|\s)*\s*(\d{1,2}(?:\.\d{1,2})?)(?![\d%])")
_PCT_BEFORE = re.compile(r"(?:minimum|min\.?|at\s*least|atleast|aggregate(?:\s+of)?|above|not less than)"
                         r"\s*(?:of\s*)?(\d{2}(?:\.\d+)?)\s*%")
_PCT_AFTER = re.compile(r"(\d{2}(?:\.\d+)?)\s*%\s*(?:marks|aggregate|throughout|and above|or above|"
                        r"in (?:all|academics|10th|12th|graduation|ug|b\.?\s?tech|be|degree))")
_ACADEMIC = re.compile(r"marks|aggregate|academic|10th|12th|graduation|cgpa|degree|throughout|ssc|hsc|"
                       r"b\.?\s?tech|percentage|eligib|qualification")

_DEGREE_PATTERNS = {
    "btech": re.compile(r"\bb\.?\s?tech\b|\bb\.\s?e\b\.?|\bbe(?=\s*/\s*b\.?\s?tech)|"
                        r"bachelor(?:'?s)? (?:of|in) (?:engineering|technology)"),
    "mtech": re.compile(r"\bm\.?\s?tech\b|\bm\.\s?e\b\.?|master(?:'?s)? (?:of|in) (?:engineering|technology)"),
    "bsc": re.compile(r"\bb\.?\s?sc\b|bachelor(?:'?s)? (?:of|in) science"),
    "bca": re.compile(r"\bbca\b"),
    "mca": re.compile(r"\bmca\b"),
    "msc": re.compile(r"\bm\.?\s?sc\b|master(?:'?s)? (?:of|in) science"),
    "mba": re.compile(r"\bmba\b|\bpgdm\b|\bpgdba\b"),
    "bcom": re.compile(r"\bb\.?\s?com\b"),
    "bba": re.compile(r"\bbba\b"),
}
DEGREE_SHORT = {"btech": "B.Tech", "mtech": "M.Tech", "bsc": "B.Sc", "bca": "BCA", "mca": "MCA",
                "msc": "M.Sc", "mba": "MBA", "bcom": "B.Com", "bba": "BBA"}
_REQUIREMENT = re.compile(r"eligib|qualification|degree|education|pursuing|graduat|candidates?\s+(?:with|from|having)|"
                          r"must\s+(?:have|hold|be)|required|only|open to")
_SOFT = re.compile(r"prefer|plus|bonus|nice to have|good to have|advantage|desirable|ideally")
_ANY_DEGREE = re.compile(r"any (?:graduate|degree|discipline|stream|branch|bachelor)|all (?:graduates|streams|branches)|"
                         r"or equivalent|or any|equivalent degree")


def _years(raw: str) -> set[int]:
    nums = [int(y) for y in re.findall(_YEAR, raw)]
    out = set(nums)
    # "2023-2025" or "2023 to 2025" is a range
    for a, b in re.findall(rf"({_YEAR})\s*(?:-|–|—|\bto\b)\s*({_YEAR})", raw):
        lo, hi = int(a), int(b)
        if 0 < hi - lo <= 5:
            out.update(range(lo, hi + 1))
    return out


def _batches(text: str) -> frozenset[int]:
    found: set[int] = set()
    for pat in (_YEARS_THEN_WORD, _WORD_THEN_YEARS):
        for m in pat.finditer(text):
            found |= _years(m.group(1))
    return frozenset(found)


def _min_cgpa(text: str) -> float | None:
    vals = [float(m.group(1)) for pat in (_CGPA_AFTER, _CGPA_BEFORE) for m in pat.finditer(text)]
    vals = [v for v in vals if 5 <= v <= 10]  # skips 4-point GPAs and stray numbers
    return min(vals) if vals else None  # several numbers: the lowest one lets the most people in


def _min_pct(text: str) -> float | None:
    vals = []
    for pat in (_PCT_BEFORE, _PCT_AFTER):
        for m in pat.finditer(text):
            v = float(m.group(1))
            window = text[max(0, m.start() - 60): m.end() + 60]
            if 40 <= v <= 95 and _ACADEMIC.search(window):
                vals.append(v)
    return min(vals) if vals else None


def _degrees(original: str) -> frozenset[str]:
    # Split into lines / sentences. "B.Tech" has no space after the dot, so it stays whole.
    parts = re.split(r"[\n•;]|(?<=[a-z0-9)])\.\s+(?=[A-Z])", original)
    found: set[str] = set()
    for part in parts:
        s = part.lower()
        if not _REQUIREMENT.search(s) or _SOFT.search(s):
            continue
        if _ANY_DEGREE.search(s):
            return frozenset()  # "any graduate" / "or equivalent": open to everyone
        found |= {k for k, pat in _DEGREE_PATTERNS.items() if pat.search(s)}
    return frozenset(found)


@lru_cache(maxsize=20000)
def read(text: str) -> Eligibility:
    """What a posting (title + description) says about who can apply."""
    if not text:
        return Eligibility()
    low = text.lower()
    return Eligibility(batches=_batches(low), min_cgpa=_min_cgpa(low), min_pct=_min_pct(low),
                       degrees=_degrees(text))


def of(job: Job) -> Eligibility:
    return read(f"{job.title}\n{job.description or ''}")


# ---------------------------------------------------------------- matching

def blocker(job: Job, user: User) -> str | None:
    """Why the posting rules this user out ("batch", "cgpa", "degree"), or None if it doesn't."""
    if user.batch is None and user.cgpa is None and user.degree in (None, "other"):
        return None
    e = of(job)
    if user.batch is not None and e.batches and user.batch not in e.batches:
        return "batch"
    if user.cgpa is not None and (e.min_cgpa or e.min_pct):
        meets_cgpa = e.min_cgpa is not None and user.cgpa + 1e-9 >= e.min_cgpa
        meets_pct = e.min_pct is not None and user.cgpa * 10 >= e.min_pct
        if not (meets_cgpa or meets_pct):
            return "cgpa"
    if user.degree in DEGREES and e.degrees:
        can_apply_with = DEGREES[user.degree][1]
        if can_apply_with and not (can_apply_with & e.degrees):
            return "degree"
    return None


def eligible(job: Job, user: User) -> bool:
    return blocker(job, user) is None


def names_batch(job: Job, user: User) -> bool:
    """The posting explicitly asks for this user's batch: a strong fit for a fresher."""
    return user.batch is not None and user.batch in of(job).batches


def _batch_text(batches: frozenset[int]) -> str:
    ys = sorted(batches)
    if len(ys) >= 3 and ys[-1] - ys[0] == len(ys) - 1:
        return f"{ys[0]} to {ys[-1]}"
    return ", ".join(str(y) for y in ys)


def tag(job: Job) -> str:
    """One short line for the alert, like "🎓 2025, 2026 batch · 7+ CGPA · B.Tech, MCA"."""
    e = of(job)
    if not e:
        return ""
    bits = []
    if e.batches:
        bits.append(f"{_batch_text(e.batches)} batch")
    if e.min_cgpa:
        bits.append(f"{e.min_cgpa:g}+ CGPA")
    elif e.min_pct:
        bits.append(f"{e.min_pct:g}%+ marks")
    if e.degrees:
        bits.append(", ".join(DEGREE_SHORT[d] for d in sorted(e.degrees, key=list(DEGREE_SHORT).index)))
    return "🎓 " + " · ".join(bits)
