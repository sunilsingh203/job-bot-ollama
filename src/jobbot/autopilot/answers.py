"""Answer bank: ask each form question once, ever.

When a company form has a required question jobbot has no answer for, the question is logged
in `data/questions.json` with the jobs waiting on it. You answer it once, in the dashboard's
"Questions" tab or with `jobbot auto questions --answer`. The answer is saved in
`data/answers.yaml` and used for that same question on every later form, and the jobs that were
waiting on it are filled again by the next `jobbot auto apply` / `auto loop`.

The answers are yours (CLAUDE.md rule 5): jobbot never writes one itself. A question is matched
on its exact wording (case, punctuation and "required" marks ignored) and, for a choice
question, its exact set of options. Never fuzzy.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import yaml

ANSWERS_FILE = "answers.yaml"
QUESTIONS_FILE = "questions.json"
_REQUIRED_MARK = re.compile(r"[*✱]|\(\s*required\s*\)|\brequired\b\s*$", re.IGNORECASE)
_PLACEHOLDER = re.compile(r"^\s*(select|choose|please|--)", re.IGNORECASE)
_OPTIONS_SEP = " || "


def normalize_question(label: str) -> str:
    """Lowercase words, no punctuation, no "*" / "(required)" marks."""
    text = _REQUIRED_MARK.sub(" ", label or "")
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def display_label(label: str) -> str:
    """A question as you read it: one line, without a trailing "*" / "✱" / "(required)"."""
    text = " ".join((label or "").split())
    return re.sub(r"(\s*([*✱]|\(\s*required\s*\)))+$", "", text, flags=re.IGNORECASE)


def real_options(options: Sequence[str] | None) -> list[str]:
    """A choice question's options without placeholders ("Select...", "--") or repeats."""
    out: list[str] = []
    for option in options or []:
        text = str(option or "").strip()
        if text and not _PLACEHOLDER.match(text) and text not in out:
            out.append(text)
    return out


def question_key(label: str, options: Sequence[str] | None = None) -> str:
    """What a question is matched on: its wording, plus its options for a choice question
    ("Gender" with Male/Female and "Gender" with Man/Woman are different questions)."""
    base = normalize_question(label)
    opts = sorted({normalize_question(o) for o in real_options(options)} - {""})
    return base + (_OPTIONS_SEP + " | ".join(opts) if base and opts else "")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _stamp(value: object, default: str) -> str:
    """A saved-at time as ISO text (YAML turns unquoted times into datetime objects)."""
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value) if value else default


def _text(value: object) -> str:
    """An answer as text. YAML reads an unquoted yes/no as true/false."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return "" if value is None else str(value).strip()


@dataclass
class Question:
    """A required form question the filler had no (fitting) answer for."""

    label: str
    kind: str = "text"  # text | textarea | select | radio | checkbox | combobox | number | ...
    options: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return question_key(self.label, self.options)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


class AnswerBank:
    """`data/answers.yaml`: a list of {question, options?, answer, saved}. Plain YAML you can
    edit by hand; an entry without `saved` counts as saved when the file was last changed."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.entries: dict[str, dict] = {}  # key -> {question, options, answer, saved}
        if path is None or not path.exists():
            return
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        except yaml.YAMLError as e:
            raise ValueError(f"{path}: not valid YAML ({e})") from e
        if not isinstance(raw, list):
            raise ValueError(f"{path}: expected a list of entries with 'question' and 'answer'")
        edited = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
        for item in raw:
            if not isinstance(item, dict):
                continue
            question = _text(item.get("question"))
            answer = _text(item.get("answer"))
            options = item.get("options")
            options = [_text(o) for o in options] if isinstance(options, list) else []
            key = question_key(question, options)
            if key and answer:
                self.entries[key] = {
                    "question": question,
                    "options": real_options(options),
                    "answer": answer,
                    "saved": _stamp(item.get("saved"), edited),
                }

    def lookup(self, key: str) -> dict | None:
        """The saved entry for a question key: same wording and options, else (choice
        questions) the same wording saved without options."""
        entry = self.entries.get(key)
        if entry is None and _OPTIONS_SEP in key:
            entry = self.entries.get(key.split(_OPTIONS_SEP)[0])
        return entry

    def get(self, label: str, options: Sequence[str] | None = None) -> str | None:
        entry = self.lookup(question_key(label, options))
        return entry["answer"] if entry else None

    def set(self, question: str, answer: str, options: Sequence[str] | None = None) -> str:
        """Save your answer to a question. Returns the question's key."""
        answer = _text(answer)
        key = question_key(question, options)
        if not key or not answer:
            raise ValueError("both the question and the answer are needed")
        self.entries[key] = {
            "question": display_label(question),
            "options": real_options(options),
            "answer": answer,
            "saved": _now(),
        }
        self.save()
        return key

    def remove(self, key: str) -> bool:
        gone = self.entries.pop(key, None) is not None
        if gone:
            self.save()
        return gone

    def save(self) -> None:
        if self.path is None:
            return
        items = []
        for e in sorted(self.entries.values(), key=lambda e: (e["question"].lower(), e["options"])):
            item: dict[str, object] = {"question": e["question"]}
            if e["options"]:
                item["options"] = list(e["options"])
            item["answer"] = e["answer"]
            item["saved"] = e["saved"]
            items.append(item)
        header = (
            "# Your answers to company-form questions (jobbot auto apply). Edit or delete freely.\n"
            "# An answer is used only for a question with this wording (and these options).\n"
        )
        body = yaml.safe_dump(items, allow_unicode=True, sort_keys=False, width=100)
        _write_atomic(self.path, header + body)


class QuestionLog:
    """`data/questions.json`: the questions each job's form is waiting on, and when that job
    was last tried. A question is settled for a job once you save an answer for it after that
    try; until then it is open (with no answer, or with a saved answer that did not fit)."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.questions: dict[str, dict] = {}  # key -> {question, kind, options}
        self.jobs: dict[str, dict] = {}  # job id -> {tried, questions: [key, ...]}
        if path is None or not path.exists():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # a damaged log only loses the waiting list; it is rebuilt on the next fill
        if isinstance(raw, dict):
            questions = raw.get("questions")
            jobs = raw.get("jobs")
            if isinstance(questions, dict):
                self.questions = {k: v for k, v in questions.items() if isinstance(v, dict)}
            if isinstance(jobs, dict):
                self.jobs = {
                    k: v for k, v in jobs.items() if str(k).isdigit() and isinstance(v, dict)
                }

    def record(self, job_id: int, questions: list[Question], when: str | None = None) -> None:
        """What a fill of this job could not answer (replaces the job's earlier list)."""
        keys: list[str] = []
        for q in questions:
            key = q.key
            if not key or key in keys:
                continue
            keys.append(key)
            self.questions[key] = {
                "question": display_label(q.label),
                "kind": q.kind,
                "options": q.options,
            }
        if keys:
            self.jobs[str(job_id)] = {"tried": when or _now(), "questions": keys}
        else:
            self.jobs.pop(str(job_id), None)
        self.save()

    def forget_job(self, job_id: int) -> None:
        if self.jobs.pop(str(job_id), None) is not None:
            self.save()

    def _pending(self, bank: AnswerBank) -> Iterator[tuple[int, str, dict | None]]:
        """(job id, question key, saved entry or None) for each question a job waits on."""
        for job_id, info in self.jobs.items():
            tried = str(info.get("tried") or "")
            for key in info.get("questions") or []:
                entry = bank.lookup(key)
                if entry is None or entry["saved"] <= tried:
                    yield int(job_id), key, entry

    def open_questions(self, bank: AnswerBank) -> list[dict]:
        """Questions still to answer, most-waited-on first: {key, question, kind, options,
        job_ids, did_not_fit (your saved answer that the form rejected, or None)}."""
        waiting: dict[str, dict] = {}
        for job_id, key, entry in self._pending(bank):
            info = self.questions.get(key, {})
            q = waiting.setdefault(
                key,
                {
                    "key": key,
                    "question": info.get("question") or key,
                    "kind": info.get("kind") or "text",
                    "options": real_options(info.get("options")),
                    "job_ids": [],
                    "did_not_fit": None,
                },
            )
            q["job_ids"].append(job_id)
            if entry is not None:
                q["did_not_fit"] = entry["answer"]
        for q in waiting.values():
            q["job_ids"].sort()
        return sorted(waiting.values(), key=lambda q: (-len(q["job_ids"]), q["question"].lower()))

    def ready_jobs(self, bank: AnswerBank) -> list[int]:
        """Jobs whose every question you have answered since the job was last tried."""
        waiting = {job_id for job_id, _, _ in self._pending(bank)}
        return sorted(
            int(job_id)
            for job_id, info in self.jobs.items()
            if info.get("questions") and int(job_id) not in waiting
        )

    def save(self) -> None:
        if self.path is None:
            return
        data = {"questions": self.questions, "jobs": self.jobs}
        _write_atomic(self.path, json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True))
