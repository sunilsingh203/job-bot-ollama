"""Knock-out questions: a form question whose honest answer rules the job out.

"Are you authorized to work in the US?" -> No, "Will you require visa sponsorship?" -> Yes,
"Are you willing to work from our Berlin office?" -> No, "Do you have 3+ years of experience?"
with 0.8 years: an application sent anyway is rejected unread and uses one of the day's slots.
The unattended run skips such a job (status `skipped`, reason "not eligible: ...", undo with
`jobbot auto undo ID`); an attended run only warns, you decide.

The answer is always yours: your saved answer (data/answers.yaml) or profile.yaml. One rule
reads profile.yaml directly: a yes/no question asking for more years than your
`total_experience_years`. Nothing is guessed: a question without an answer is no knock-out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from jobbot.autopilot.filler import Field, ProfileAnswers, pick_option


@dataclass(frozen=True)
class Rule:
    pattern: re.Pattern[str]
    bad: str  # "yes" | "no": the answer that rules the job out
    reason: str
    flip_without: bool = False  # "Can you work without sponsorship?": then "No" rules it out


RULES = [
    Rule(
        re.compile(
            r"\b(authori[sz]ed|eligible|permitted|entitled|legally able)\s+to\s+work\b"
            r"|\bright to work\b|\bwork (permit|authori[sz]ation)\b",
            re.IGNORECASE,
        ),
        "no",
        "not authorized to work there",
    ),
    Rule(
        re.compile(r"\bsponsor", re.IGNORECASE),
        "yes",
        "needs visa sponsorship",
        flip_without=True,
    ),
    Rule(
        re.compile(
            r"\b(willing|able|open|prepared|happy)\s+to\s+(relocate|commute"
            r"|work\s+(on[\s-]?site|in[\s-](the\s+)?office|from\s+(the|our)\s+office"
            r"|in\s+person))",
            re.IGNORECASE,
        ),
        "no",
        "can't work from that place",
    ),
    Rule(
        re.compile(r"\bclearance\b", re.IGNORECASE),
        "no",
        "needs a security clearance",
    ),
]
_WITHOUT = re.compile(r"\bwithout\b", re.IGNORECASE)
_YEARS_ASKED = re.compile(r"\b(\d{1,2})\s*\+?\s*(?:or more |plus )?years?\b", re.IGNORECASE)
_YES_NO_QUESTION = re.compile(r"^\W*(do|does|have|has|are|is|will|would|can|could)\b", re.I)
_ABOUT_EXPERIENCE = re.compile(r"experience|worked|working", re.IGNORECASE)
_SOFT = re.compile(r"prefer|nice to have|bonus|ideally|desirable", re.IGNORECASE)
_NEGATION = re.compile(r"\b(not|don t|do not|won t|will not|cannot|can t|am not|haven t)\b")


def polarity(answer: str) -> str | None:
    """'yes' / 'no' for an answer or option text ("No, I will not require..." -> no)."""
    text = " ".join(re.sub(r"[^\w\s]", " ", (answer or "").lower()).split())
    if re.match(r"^(yes|y|true)\b", text):
        return "yes"
    if re.match(r"^(no|n|false)\b", text) or _NEGATION.search(text):
        return "no"
    if re.match(r"^i (am|will|do|have|can|would)\b", text):
        return "yes"
    return None


def _options(f: Field, fields: list[Field]) -> list[str] | None:
    if f.type in ("radio", "checkbox"):
        return [g.option for g in fields if g.type == f.type and g.name == f.name]
    if f.tag == "select":
        return f.options
    return None


def knockouts(fields: list[Field], answers: ProfileAnswers) -> list[str]:
    """The form's questions that your own answers rule you out of, as
    "question -> answer (why)"."""
    found: list[str] = []
    seen: set[str] = set()
    for f in fields:
        label = (f.label or "").strip()
        if f.type == "file" or not label or f"{f.name}|{label}" in seen:
            continue
        seen.add(f"{f.name}|{label}")
        options = _options(f, fields)
        answer = answers.answer(label, options)
        if answer is not None and options:
            answer = pick_option(options, answer)
        hit = _rule_hit(label, answer) or _years_hit(label, answer, answers)
        if hit:
            found.append(f"{label} -> {hit}")
    return found


def _rule_hit(label: str, answer: str | None) -> str | None:
    if answer is None:
        return None
    for rule in RULES:
        if rule.pattern.search(label):
            bad = rule.bad
            if rule.flip_without and _WITHOUT.search(label):
                bad = "no" if bad == "yes" else "yes"
            return f"{answer} ({rule.reason})" if polarity(answer) == bad else None
    return None


def _years_hit(label: str, answer: str | None, answers: ProfileAnswers) -> str | None:
    """A yes/no question asking for N+ years of experience."""
    asked = _YEARS_ASKED.search(label)
    if not (asked and _YES_NO_QUESTION.search(label) and _ABOUT_EXPERIENCE.search(label)):
        return None
    if answer is not None and polarity(answer) is not None:
        if polarity(answer) == "no":
            return f"{answer} (asks for {asked.group(1)}+ years)"
        return None
    years = answers.p.total_experience_years
    if years is not None and not _SOFT.search(label) and int(asked.group(1)) > years:
        return f"No (asks for {asked.group(1)}+ years; profile.yaml says {years:g})"
    return None
