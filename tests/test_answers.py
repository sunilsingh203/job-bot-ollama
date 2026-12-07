"""Answer bank: questions asked once, saved answers reused, waiting jobs retried."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console
from streamlit.testing.v1 import AppTest
from typer.testing import CliRunner

from jobbot import cli
from jobbot.autopilot.answers import (
    ANSWERS_FILE,
    QUESTIONS_FILE,
    AnswerBank,
    Question,
    QuestionLog,
    display_label,
    question_key,
)
from jobbot.autopilot.fetch import store_job
from jobbot.autopilot.filler import ProfileAnswers, fill_form
from jobbot.config import AutopilotSettings, Profile, Settings
from jobbot.db import JobStore
from jobbot.models import Decision, Job

PAST = "2000-01-01T00:00:00"  # a job tried long before any answer was saved
FUTURE = "2999-01-01T00:00:00"  # a job tried after every answer was saved
SHIFT = Question("Which shift suits you? *", "select", ["Day", "Night"])
WHY = Question("Why do you want to join us?", "textarea")


def profile() -> Profile:
    return Profile.model_validate(
        {"name": "Test Person", "total_experience_years": 0.8, "email": "test@example.com"}
    )


# --------------------------------------------------------------------------- keys


def test_key_ignores_case_punctuation_and_required_marks():
    assert question_key("Which shift suits you? *") == question_key("which SHIFT suits you")
    assert question_key("Visa status (required)") == question_key("Visa status")
    assert question_key("Gender ✱") == question_key("gender")


def test_display_label_drops_required_marks_and_line_breaks():
    assert display_label("What is your gender?*") == "What is your gender?"
    assert display_label("Do you have a relative here?✱ ") == "Do you have a relative here?"
    assert display_label("Visa status (Required)") == "Visa status"
    assert display_label("Authorized to work in\n   the US? *") == "Authorized to work in the US?"
    assert display_label("5 * 3 = ?") == "5 * 3 = ?"  # only a trailing mark


def test_choice_questions_with_other_options_are_other_questions():
    a = question_key("Gender", ["Select...", "Male", "Female"])
    assert a == question_key("Gender", ["Female", "Male"])  # placeholder and order ignored
    assert a != question_key("Gender", ["Man", "Woman", "Prefer not to say"])
    assert a != question_key("Gender")


# --------------------------------------------------------------------------- answer bank


def test_bank_saves_and_reloads(tmp_path):
    path = tmp_path / ANSWERS_FILE
    bank = AnswerBank(path)
    bank.set(SHIFT.label, "Night", SHIFT.options)
    bank.set(WHY.label, "I like the product.")
    again = AnswerBank(path)
    assert again.get("Which shift suits you?", ["Select...", "Night", "Day"]) == "Night"
    assert again.get("Which shift suits you?", ["Morning", "Evening"]) is None  # other options
    assert again.get("why do you want to join us") == "I like the product."
    assert path.read_text(encoding="utf-8").startswith("# Your answers")


def test_a_plain_answer_is_offered_to_the_same_question_with_options(tmp_path):
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    bank.set("Notice period", "30 days")
    assert bank.get("Notice period", ["Immediate", "30 days", "60 days"]) == "30 days"


def test_hand_edited_file(tmp_path):
    path = tmp_path / ANSWERS_FILE
    path.write_text(
        "- question: Do you need sponsorship?\n  answer: no\n"  # YAML reads this as False
        "- question: Empty one\n  answer: ''\n"
        "- just text\n",
        encoding="utf-8",
    )
    bank = AnswerBank(path)
    assert bank.get("Do you need sponsorship?") == "No"
    assert bank.get("Empty one") is None
    assert len(bank.entries) == 1
    # no `saved` time: counts as saved when the file was changed
    assert bank.lookup(question_key("Do you need sponsorship?"))["saved"] > PAST


@pytest.mark.parametrize("text", ["question: [unclosed", "question: x\nanswer: y\n"])
def test_broken_or_wrong_shape_file_is_an_error(tmp_path, text):
    path = tmp_path / ANSWERS_FILE
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=ANSWERS_FILE):
        AnswerBank(path)


def test_blank_answer_is_refused(tmp_path):
    with pytest.raises(ValueError):
        AnswerBank(tmp_path / ANSWERS_FILE).set("Why us?", "   ")


# --------------------------------------------------------------------------- question log


def test_open_questions_then_ready_after_answering(tmp_path):
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    log = QuestionLog(tmp_path / QUESTIONS_FILE)
    log.record(1, [SHIFT, WHY], when=PAST)
    log.record(2, [SHIFT], when=PAST)
    open_qs = log.open_questions(bank)
    shown = [q["question"] for q in open_qs]
    assert shown == ["Which shift suits you?", WHY.label]  # most-waited first, mark dropped
    assert open_qs[0]["job_ids"] == [1, 2] and open_qs[0]["options"] == ["Day", "Night"]
    assert log.ready_jobs(bank) == []

    bank.set(SHIFT.label, "Day", SHIFT.options)
    assert log.ready_jobs(bank) == [2]  # job 1 still waits on WHY
    bank.set(WHY.label, "Because.")
    assert log.ready_jobs(bank) == [1, 2]
    assert log.open_questions(bank) == []
    # it all survives a restart
    assert QuestionLog(tmp_path / QUESTIONS_FILE).ready_jobs(AnswerBank(bank.path)) == [1, 2]


def test_saved_answer_the_form_rejected_is_asked_again(tmp_path):
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    bank.set("City you live in", "Pune")
    log = QuestionLog(tmp_path / QUESTIONS_FILE)
    # tried after the answer was saved and still not filled (e.g. no suggestion matched)
    log.record(7, [Question("City you live in", "combobox")], when=FUTURE)
    [q] = log.open_questions(bank)
    assert q["did_not_fit"] == "Pune" and q["job_ids"] == [7]
    assert log.ready_jobs(bank) == []  # no endless retries with the same answer


def test_filled_job_leaves_the_log(tmp_path):
    log = QuestionLog(tmp_path / QUESTIONS_FILE)
    log.record(1, [WHY], when=PAST)
    log.record(1, [])  # the next fill answered everything
    assert log.jobs == {}
    log.record(2, [WHY], when=PAST)
    log.forget_job(2)
    assert QuestionLog(tmp_path / QUESTIONS_FILE).jobs == {}


def test_damaged_log_starts_empty(tmp_path):
    path = tmp_path / QUESTIONS_FILE
    path.write_text("{not json", encoding="utf-8")
    assert QuestionLog(path).jobs == {}
    path.write_text(json.dumps({"jobs": {"x": {}, "3": "bad"}, "questions": []}), "utf-8")
    log = QuestionLog(path)
    assert log.jobs == {} and log.questions == {}


# --------------------------------------------------------------------------- filler


def test_saved_answer_beats_profile_patterns_and_no_answer_rules(tmp_path):
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    skill = "How many years of experience do you have with Kubernetes?"
    p = Profile.model_validate(
        {
            "name": "Test Person",
            "total_experience_years": 0.8,
            "custom_answers": [{"match": "relative", "answer": "No"}],
        }
    )
    answers = ProfileAnswers(p, bank)
    assert answers.answer(skill) is None  # never guessed from total experience
    assert answers.answer("Do you have a relative working here?") == "No"
    bank.set(skill, "1")
    bank.set("Do you have a relative working here?", "Yes, my cousin in Sales")
    assert answers.answer(skill) == "1"
    assert answers.answer("Do you have a relative working here?") == "Yes, my cousin in Sales"


def _field(idx, label, *, tag="input", type_="text", name=None, option="", options=()):
    return {
        "idx": idx,
        "tag": tag,
        "type": type_,
        "name": name or f"f{idx}",
        "label": label,
        "option": option,
        "required": True,
        "value": "",
        "combobox": False,
        "options": list(options),
    }


class FormPage:
    """Just enough of a Playwright page for fill_form (no browser)."""

    def __init__(self, fields):
        self.fields, self.values, self.checked = fields, {}, []

    def evaluate(self, js):
        return self.fields

    def fill(self, selector, value):
        self.values[selector] = value

    def select_option(self, selector, label):
        self.values[selector] = label

    def check(self, selector):
        self.checked.append(selector)

    def locator(self, selector):
        return SimpleNamespace(blur=lambda: None)

    def wait_for_timeout(self, ms):
        pass

    def input_value(self, selector):
        return self.values.get(selector, "")


FORM = [
    _field(0, SHIFT.label, tag="select", type_="select-one", options=["Select...", "Day", "Night"]),
    _field(1, "Pick a team", type_="radio", name="team", option="Platform"),
    _field(2, "Pick a team", type_="radio", name="team", option="Payments"),
    _field(3, WHY.label, tag="textarea", type_="textarea"),
]


def test_fill_form_logs_unanswered_questions_then_uses_your_answers(tmp_path):
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    page = FormPage(FORM)
    result = fill_form(page, ProfileAnswers(profile(), bank), tmp_path / "cv.pdf", print)
    logged = {q.label: q for q in result.questions}
    assert set(logged) == {SHIFT.label, "Pick a team", WHY.label}
    assert logged[SHIFT.label].options == ["Day", "Night"]  # "Select..." dropped
    assert logged["Pick a team"].options == ["Platform", "Payments"]
    assert logged[WHY.label].kind == "textarea"

    for q, answer in zip(result.questions, ["Night", "Payments", "I like it."], strict=True):
        bank.set(q.label, answer, q.options)
    page = FormPage(FORM)
    result = fill_form(page, ProfileAnswers(profile(), bank), tmp_path / "cv.pdf", print)
    assert result.questions == [] and result.unanswered == []
    assert page.values['[data-jobbot="0"]'] == "Night"
    assert page.checked == ['[data-jobbot="2"]']
    assert page.values['[data-jobbot="3"]'] == "I like it."


@pytest.mark.parametrize(
    ("label", "expected"),
    [  # wording seen on live forms (2026-12-08 dry run)
        ("Preferred First Name *", "Test"),  # "preferred" is not "referred"
        ("Preferred Last Name*", "Person"),
        ("Current company name?*", "Acme Corp"),
        ("Current company ✱", "Acme Corp"),
        ("Current job location?*", "Pune, India"),
        ("Were you referred by a current employee?", None),
        ("Referrer name", None),
    ],
)
def test_live_form_labels(label, expected):
    p = Profile.model_validate(
        {
            "name": "Test Person",
            "total_experience_years": 0.8,
            "current_company": "Acme Corp",
            "current_location": "Pune, India",
        }
    )
    assert ProfileAnswers(p, None).answer(label) == expected


def test_consent_questions_are_never_answered_or_saved(tmp_path):
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    consent = ["Select...", "I agree", "I do not agree"]
    bank.set("Consent to Privacy Notice", "I agree", consent)  # even if put there by hand
    bank.set("Do you have an AWS certification?", "No", ["Yes", "No"])
    fields = [
        _field(
            0, "Consent to Privacy Notice *", tag="select", type_="select-one", options=consent
        ),  # fmt: skip
        _field(1, "Privacy Statement", type_="radio", name="ps", option="I acknowledge"),
        _field(2, "Candidate AI Usage Attestation", tag="textarea", type_="textarea"),
        _field(
            3,
            "Do you have an AWS certification?",
            tag="select",
            type_="select-one",
            options=["Yes", "No"],
        ),  # fmt: skip
    ]
    page = FormPage(fields)
    result = fill_form(page, ProfileAnswers(profile(), bank), tmp_path / "cv.pdf", print)
    assert page.values == {'[data-jobbot="3"]': "No"} and page.checked == []
    assert result.questions == []  # nothing offered for the answer bank
    assert len([u for u in result.unanswered if "consent" in u]) == 3


# --------------------------------------------------------------------------- retries


@pytest.fixture
def store(tmp_path):
    with JobStore(tmp_path / "jobs.db") as s:
        yield s


def _approved(store: JobStore, key: str) -> int:
    store_job(store, Job(platform="lever", job_key=key, title=f"Dev {key}", description=f"jd {key}",
                         easy_apply=True))  # fmt: skip
    job_id = store.get_by_key("lever", key)["id"]
    d = Decision(decision="apply", stage="llm", reason="fit", resume_id="software_dev", score=90)
    store.save_decision(job_id, d)
    store.approve(job_id, known_resume_ids=["software_dev"])
    return job_id


def test_answered_jobs_are_tried_again_before_new_ones(store, tmp_path, monkeypatch):
    from jobbot.autopilot import apply as mod

    waiting = _approved(store, "a:1")
    mod._note_tried(store, waiting, "needs you: Why do you want to join us?")
    fresh = _approved(store, "a:2")
    log = QuestionLog(tmp_path / QUESTIONS_FILE)
    log.record(waiting, [WHY], when=PAST)
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    calls: list[int] = []
    monkeypatch.setattr(mod, "_apply_one", lambda *a, **k: calls.append(a[5]["id"]))
    monkeypatch.setattr(mod, "human_pause", lambda a, b: None)

    def run():
        calls.clear()
        mod.apply_approved(None, store, None, profile(), AutopilotSettings(), unattended=True,
                           bank=bank, questions=log, notify=lambda m: None)  # fmt: skip
        return list(calls)

    assert run() == [fresh]  # unattended: a tried job waits for your answer
    bank.set(WHY.label, "Because.")
    assert run()[0] == waiting  # answered since: filled again first


def test_retry_list_drops_jobs_that_are_no_longer_approved(store, tmp_path):
    from jobbot.autopilot.apply import retry_rows

    job_id = _approved(store, "a:1")
    log = QuestionLog(tmp_path / QUESTIONS_FILE)
    log.record(job_id, [WHY], when=PAST)
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    bank.set(WHY.label, "Because.")
    assert [r["id"] for r in retry_rows(store, bank, log, 5)] == [job_id]
    store.undo_review(job_id)  # back to pending_review
    assert retry_rows(store, bank, log, 5) == []
    assert str(job_id) not in log.jobs


# --------------------------------------------------------------------------- CLI


@pytest.fixture
def settings(tmp_path, monkeypatch) -> Settings:
    s = Settings(data_dir=tmp_path, config_dir=tmp_path / "config")
    monkeypatch.setattr(cli, "load_settings", lambda: s)
    monkeypatch.setattr(cli, "console", Console(width=400, color_system=None))
    return s


def test_cli_lists_and_answers_questions(settings):
    log = QuestionLog(settings.data_dir / QUESTIONS_FILE)
    log.record(1, [SHIFT, WHY], when=PAST)
    runner = CliRunner()
    out = runner.invoke(cli.app, ["auto", "questions"])
    assert out.exit_code == 0, out.output
    assert "2 question(s)" in out.output and "options: Day / Night" in out.output

    out = runner.invoke(cli.app, ["auto", "questions", "--answer"], input="2\nI like it.\n")
    assert out.exit_code == 0, out.output
    assert "2 answer(s) saved" in out.output
    bank = AnswerBank(settings.data_dir / ANSWERS_FILE)
    assert bank.get(SHIFT.label, SHIFT.options) == "Night"
    assert QuestionLog(settings.data_dir / QUESTIONS_FILE).ready_jobs(bank) == [1]


def test_cli_refuses_an_answer_that_is_not_an_option(settings):
    QuestionLog(settings.data_dir / QUESTIONS_FILE).record(1, [SHIFT], when=PAST)
    out = CliRunner().invoke(cli.app, ["auto", "questions", "--answer"], input="Evening\n")
    assert out.exit_code == 0, out.output
    assert "Not one of the options" in out.output and "0 answer(s) saved" in out.output


# --------------------------------------------------------------------------- dashboard


def page_with_answers(db_path: str, resumes_dir: str, answers_dir: str) -> None:
    from pathlib import Path

    from jobbot.dashboard.app import render

    render(Path(db_path), Path(resumes_dir), list_limit=50, answers_dir=Path(answers_dir))


def test_dashboard_questions_tab_saves_an_answer(store, tmp_path):
    from jobbot.dashboard.app import _widget_key

    job_id = _approved(store, "a:1")
    QuestionLog(tmp_path / QUESTIONS_FILE).record(job_id, [SHIFT], when=PAST)
    at = AppTest.from_function(
        page_with_answers,
        kwargs={"db_path": str(tmp_path / "jobs.db"), "resumes_dir": str(tmp_path / "none"),
                "answers_dir": str(tmp_path)},
        default_timeout=60,
    )  # fmt: skip
    at.run()
    assert not at.exception, at.exception
    assert any(t.label.startswith("Questions (1)") for t in at.tabs)
    widget = _widget_key("qa", SHIFT.key)
    at.selectbox(key=widget).set_value("Night")
    at.button(key=f"{widget}-save").click()
    at.run()
    assert not at.exception, at.exception
    assert AnswerBank(Path(tmp_path) / ANSWERS_FILE).get(SHIFT.label, SHIFT.options) == "Night"
    assert any(t.label.startswith("Questions (0)") for t in at.tabs)


def test_dashboard_shows_at_most_questions_shown(store, tmp_path, monkeypatch):
    from jobbot.dashboard import app

    monkeypatch.setattr(app, "QUESTIONS_SHOWN", 1)
    notice = Question("Notice period? *", "select", ["Immediate", "30 days"])
    QuestionLog(tmp_path / QUESTIONS_FILE).record(
        _approved(store, "a:1"), [SHIFT, notice], when=PAST
    )
    at = AppTest.from_function(
        page_with_answers,
        kwargs={"db_path": str(tmp_path / "jobs.db"), "resumes_dir": str(tmp_path / "none"),
                "answers_dir": str(tmp_path)},
        default_timeout=60,
    )  # fmt: skip
    at.run()
    assert not at.exception, at.exception
    assert any(t.label.startswith("Questions (2)") for t in at.tabs)
    assert len([s for s in at.selectbox if (s.key or "").startswith("qa")]) == 1
