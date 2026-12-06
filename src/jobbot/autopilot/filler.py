"""Fill company application forms (Greenhouse, Lever, Ashby) from profile.yaml.

The filler opens the form in a visible Chrome window, uploads the chosen resume and fills
every field it has a profile answer for. It never invents an answer: a question with no
profile answer is left empty and listed. Consent / terms checkboxes are left for the user.
CAPTCHAs are never touched: the user solves them.

Submit: by default the user checks the form and clicks Submit; the filler waits, sees the
confirmation page and marks the job applied. With `autopilot.auto_submit: true` the filler
clicks Submit itself, but only when every required field is filled.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from jobbot.config import Profile

Notify = Callable[[str], None]

# Marks the page as a confirmation ("thanks for applying") page.
CONFIRM_RE = re.compile(
    r"thank(s| you)\s+for\s+(applying|your application|submitting)"
    r"|application\s+(has\s+been\s+|was\s+)?(successfully\s+)?(submitted|received|sent)"
    r"|we('ve| have) received your application",
    re.IGNORECASE,
)
CONFIRM_URL_RE = re.compile(r"/thanks\b|/confirmation\b|application_confirmation", re.IGNORECASE)
SUBMIT_RE = re.compile(
    r"^\s*(submit( your| my)?( application)?|send( my)? application|apply( now)?)\s*$", re.I
)
CAPTCHA_SELECTOR = (
    "iframe[src*='hcaptcha.com'][title*='challenge' i], "
    "iframe[src*='recaptcha'][title*='challenge' i], iframe[src*='challenges.cloudflare.com']"
)
CONSENT_RE = re.compile(r"consent|agree|privacy|terms|acknowledge|gdpr|certify", re.IGNORECASE)

# (label regex, answer key). First match wins. Keys are resolved by `ProfileAnswers.value`.
# NO_ANSWER rules come first: questions that look like a profile field but are not about it
# ("How did you hear about us? (LinkedIn...)", "Emergency contact number", "Referrer name").
NO_ANSWER = "_none"
FIELD_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.IGNORECASE), key)
    for p, key in [
        (r"how did you (hear|find|learn|come)|referr|emergency|source of", NO_ANSWER),
        (r"\bfirst\s*name|given name", "first_name"),
        (r"\blast\s*name|surname|family name", "last_name"),
        (r"^\s*(full\s+|your\s+)?name\s*[*✱]?\s*$|^full name|candidate name", "name"),
        (r"e-?mail", "email"),
        (r"phone|mobile|contact number", "phone"),
        (r"^\s*linked\s*in\b|linked\s*in.{0,15}(url|profile|link)", "linkedin_url"),
        (r"git\s*hub|stack overflow", "github_url"),
        (r"portfolio|personal (web)?site|^\s*website", "portfolio_url"),
        (r"current (company|employer|organi[sz]ation)|^org\b|present employer", "current_company"),
        (r"current (job )?title|current (role|designation)", "current_title"),
        (r"notice period|how soon can you (join|start)|earliest start", "notice_period"),
        (r"current (ctc|salary|compensation|ctc in lpa)|present ctc", "current_ctc"),
        (r"expected (ctc|salary|compensation)|salary expectation|desired salary", "expected_ctc"),
        (r"years of (professional |relevant |work )?experience|total experience", "experience"),
        (r"highest (degree|qualification|education)|^\s*degree\b", "highest_degree"),
        (r"graduat(ion|ed) (year|date)|year of (graduation|passing)", "graduation_year"),
        (r"(authori[sz]ed|eligible|legally).{0,40}work.{0,40}\bindia\b", "authorized_india"),
        (
            r"(require|need).{0,40}(visa|sponsorship).{0,60}\bindia\b"
            r"|\bindia\b.{0,60}(visa|sponsorship)",
            "needs_sponsorship",
        ),
        (r"(willing|open).{0,20}relocat|relocation", "relocate"),
        (r"(willing|open).{0,30}(remote|work from home|wfh)\b", "remote_ok"),
        (r"^\s*country\b|country of residence", "country"),
        (
            r"current (location|city)|where are you (currently )?(based|located)"
            r"|^\s*(location|city)\b",
            "current_location",
        ),
    ]
]
# "Years of experience with Kubernetes" asks about one skill, not the total: left for the user.
_SKILL_EXPERIENCE = re.compile(
    r"experience\b.{0,25}\b(with|in|using|on|of)\s+(?!total\b)\w", re.IGNORECASE
)

COLLECT_JS = r"""
() => {
  const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const clean = s => (s || '').replace(/\s+/g, ' ').trim().slice(0, 300);
  const byIds = ids => ids.split(/\s+/).map(i => document.getElementById(i))
      .filter(Boolean).map(n => n.innerText).join(' ');
  // Nearest question block: Lever's li.application-question first, then generic wrappers.
  const container = el => el.closest('li.application-question, .application-question') ||
      el.closest('fieldset') || el.closest('[class*="question" i]') ||
      el.closest('[class*="form-group" i], [class*="field" i]');
  const LABEL_SEL = '.application-label, legend, label, .text';
  function labelOf(el) {
    let t = '';
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) t = l.innerText;
    }
    const plain = !['radio', 'checkbox'].includes(el.type) && el.tagName !== 'SELECT';
    if (!t && plain && el.closest('label')) t = el.closest('label').innerText;
    if (!t && el.getAttribute('aria-labelledby')) t = byIds(el.getAttribute('aria-labelledby'));
    if (!t) t = el.getAttribute('aria-label') || '';
    if (!t) {
      const q = container(el);
      const lab = q && q.querySelector(LABEL_SEL);
      if (lab) t = lab.innerText;
      if (lab && el.tagName === 'SELECT')  // a <label> wrapping the select lists its options
        for (const o of el.options) t = t.replace(o.text, '');
    }
    if (!t) t = el.placeholder || el.name || '';
    return clean(t);
  }
  function groupLabel(el) {
    const q = container(el);
    if (!q) return labelOf(el);
    const lab = q.querySelector('.application-label, legend, label:not(:has(input)), .text');
    return clean((lab || q).innerText);
  }
  const out = [];
  let i = 0;
  for (const el of document.querySelectorAll('input, textarea, select')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (type !== 'file' && !visible(el)) continue;
    // Helper inputs behind custom dropdowns (react-select): not typeable, skip them.
    if (type !== 'file' && (el.getAttribute('aria-hidden') === 'true' || el.tabIndex < 0))
      continue;
    if (el.disabled || el.readOnly) continue;
    el.setAttribute('data-jobbot', String(i));
    const isChoice = type === 'radio' || type === 'checkbox';
    out.push({
      idx: i++,
      tag: el.tagName.toLowerCase(),
      type,
      name: el.name || el.id || '',
      label: isChoice ? groupLabel(el) : labelOf(el),
      option: isChoice ? labelOf(el) : '',
      required: el.required || el.getAttribute('aria-required') === 'true' ||
                /[*✱]\s*$/.test(labelOf(el)),
      value: isChoice ? (el.checked ? 'checked' : '') : (el.value || ''),
      combobox: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete'),
      options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => o.text.trim()) : [],
    });
  }
  return out;
}
"""


@dataclass
class Field:
    idx: int
    tag: str
    type: str
    name: str
    label: str
    option: str
    required: bool
    value: str
    combobox: bool
    options: list[str]

    @property
    def selector(self) -> str:
        return f'[data-jobbot="{self.idx}"]'


@dataclass
class FillResult:
    filled: list[str] = field(default_factory=list)  # labels filled
    unanswered: list[str] = field(default_factory=list)  # required, no profile answer
    left_for_user: list[str] = field(default_factory=list)  # consent boxes, optional blanks
    resume_uploaded: bool = False
    errors: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.resume_uploaded and not self.unanswered and not self.errors

    def summary(self) -> str:
        parts = [f"filled {len(self.filled)}", "resume ok" if self.resume_uploaded else "NO RESUME"]
        if self.unanswered:
            parts.append("needs you: " + "; ".join(self.unanswered[:8]))
        if self.left_for_user:
            parts.append("left for you: " + "; ".join(self.left_for_user[:5]))
        if self.errors:
            parts.append("errors: " + "; ".join(self.errors[:3]))
        return " | ".join(parts)


class ProfileAnswers:
    """Answers from profile.yaml only. Returns None when the profile has no answer."""

    def __init__(self, profile: Profile) -> None:
        self.p = profile
        self.extra: dict[str, Any] = dict(profile.model_extra or {})
        self.custom: list[tuple[re.Pattern[str], str]] = []
        for item in self.extra.get("custom_answers") or []:
            if isinstance(item, dict) and item.get("match") and item.get("answer") is not None:
                pattern = re.compile(str(item["match"]), re.IGNORECASE)
                self.custom.append((pattern, str(item["answer"])))

    def _get(self, key: str) -> Any:
        if key in type(self.p).model_fields:
            return getattr(self.p, key)
        return self.extra.get(key)

    def _explicit(self, key: str) -> Any:
        return getattr(self.p, key) if key in self.p.model_fields_set else None

    @staticmethod
    def _yes_no(v: Any) -> str | None:
        return None if v is None else ("Yes" if v else "No")

    def value(self, key: str) -> str | None:
        name = (self.p.name or "").strip()
        match key:
            case "first_name":
                return self._get("first_name") or (name.split()[0] if name else None)
            case "last_name":
                return self._get("last_name") or (
                    name.split(maxsplit=1)[1] if len(name.split()) > 1 else None
                )
            case "name":
                return name or None
            case "notice_period":
                d = self.p.notice_period_days
                return None if d is None else ("Immediate" if d == 0 else f"{d} days")
            case "current_ctc":
                v = self.p.current_ctc_lpa
                return None if v is None else f"{v:g} LPA"
            case "expected_ctc":
                v = self.p.expected_ctc_lpa
                return None if v is None else f"{v:g} LPA"
            case "experience":
                return f"{self.p.total_experience_years:g}"
            case "authorized_india":
                return self._yes_no(self._get("authorized_to_work_in_india"))
            case "needs_sponsorship":
                return self._yes_no(self._get("needs_visa_sponsorship"))
            case "relocate":  # only when profile.yaml sets it (the model default is not a fact)
                return self._yes_no(self._explicit("open_to_relocate"))
            case "remote_ok":
                return self._yes_no(self._explicit("open_to_remote"))
            case "current_location":
                return self.p.current_location or None
            case "country":
                if self._get("country"):
                    return str(self._get("country"))
                loc = self.p.current_location or ""
                return loc.rsplit(",", 1)[-1].strip() if "," in loc else None
        v = self._get(key)
        return None if v in (None, "") else str(v)

    def answer(self, label: str) -> str | None:
        for pattern, answer in self.custom:
            if pattern.search(label):
                return answer
        for pattern, key in FIELD_RULES:
            if pattern.search(label):
                if key == NO_ANSWER:
                    return None
                if key == "experience" and _SKILL_EXPERIENCE.search(label):
                    return None
                return self.value(key)
        return None


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def pick_option(options: list[str], answer: str) -> str | None:
    """The option matching an answer, by whole words only: exact, then an option that starts
    with the answer ("Yes" -> "Yes, I am"), then (answers of 4+ letters) an option containing
    it ("bachelor" -> "Bachelor's degree"). "No" never picks "I don't know"; "12" never "1".
    """
    a = _norm(answer)
    if not a:
        return None
    clean = [o for o in options if o and not re.match(r"^(select|choose|--|please)", o, re.I)]
    word = re.compile(rf"\b{re.escape(a)}\b")
    tests = [lambda o: _norm(o) == a, lambda o: _norm(o).startswith(a + " ")]
    if len(a) >= 4:
        tests.append(lambda o: bool(word.search(_norm(o))))
    for test in tests:
        for o in clean:
            if test(o):
                return o
    return None


def collect_fields(page: Page) -> list[Field]:
    return [Field(**f) for f in page.evaluate(COLLECT_JS)]


def fill_form(page: Page, answers: ProfileAnswers, resume: Path, notify: Notify) -> FillResult:
    result = FillResult()
    fields = collect_fields(page)
    done_groups: set[str] = set()
    for f in fields:
        try:
            if f.type == "file":
                if result.resume_uploaded:
                    continue
                if re.search(r"resume|cv", f"{f.label} {f.name}", re.I) or not any(
                    re.search(r"resume|cv", f"{g.label} {g.name}", re.I)
                    for g in fields
                    if g.type == "file"
                ):
                    page.set_input_files(f.selector, str(resume))
                    result.resume_uploaded = True
                    result.filled.append("Resume")
                continue
            if f.type in ("radio", "checkbox"):
                key = f"{f.name}|{f.label}"
                if key in done_groups:
                    continue
                if f.type == "checkbox" and CONSENT_RE.search(f"{f.label} {f.option}"):
                    done_groups.add(key)
                    result.left_for_user.append(f.option or f.label)
                    continue
                ans = answers.answer(f.label)
                done_groups.add(key)
                if ans is None:
                    if f.required:
                        result.unanswered.append(f.label)
                    continue
                group = [g for g in fields if g.type == f.type and g.name == f.name]
                choice = pick_option([g.option for g in group], ans)
                if choice is None:
                    if f.required:
                        result.unanswered.append(f"{f.label} (no option matches '{ans}')")
                    continue
                target = next(g for g in group if g.option == choice)
                page.check(target.selector)
                result.filled.append(f.label)
                continue
            if f.value.strip():
                continue  # already filled (e.g. by the site's resume parser)
            ans = answers.answer(f.label)
            if ans is None:
                if f.required:
                    result.unanswered.append(f.label or f.name)
                continue
            if f.tag == "select":
                choice = pick_option(f.options, ans)
                if choice is None:
                    if f.required:
                        result.unanswered.append(f"{f.label} (no option matches '{ans}')")
                    continue
                page.select_option(f.selector, label=choice)
            elif f.combobox:
                if not _fill_combobox(page, f, ans):
                    if f.required:
                        result.unanswered.append(f"{f.label} (no option matches '{ans}')")
                    continue
            else:
                page.fill(f.selector, ans)
            result.filled.append(f.label)
        except PlaywrightError as e:
            result.errors.append(f"{f.label or f.name}: {str(e).splitlines()[0][:120]}")
    return result


def _fill_combobox(page: Page, f: Field, answer: str) -> bool:
    box = page.locator(f.selector)
    box.click()
    box.fill(answer)
    time.sleep(0.8)
    options = page.locator("[role='option']:visible")
    texts = [t.strip() for t in options.all_inner_texts()]
    choice = pick_option(texts, answer)
    if choice is None and "," in answer:  # "Pune, India" vs "Pune, Maharashtra, India"
        box.fill(answer.split(",")[0].strip())
        time.sleep(1.2)
        texts = [t.strip() for t in options.all_inner_texts()]
        city = answer.split(",")[0].strip().lower()
        choice = next((t for t in texts if t.lower().startswith(city)), None)
    if choice is None:
        box.fill("")
        page.keyboard.press("Escape")
        return False
    options.nth(texts.index(choice)).click()
    return True


def apply_url(platform: str, url: str) -> str:
    """The page that holds the application form."""
    url = url.rstrip("/")
    if platform == "lever" and not url.endswith("/apply"):
        return url + "/apply"
    if platform == "ashby" and not url.endswith("/application"):
        return url + "/application"
    return url


def captcha_showing(page: Page) -> bool:
    try:
        return any(el.is_visible() for el in page.query_selector_all(CAPTCHA_SELECTOR))
    except PlaywrightError:
        return False


def _submit_buttons(page: Page):
    return page.get_by_role("button", name=SUBMIT_RE)


def click_submit(page: Page) -> bool:
    """Click the form's Submit button. False if there is none or it can't be clicked (e.g.
    disabled while a CAPTCHA is pending); never raises."""
    try:
        button = _submit_buttons(page)
        if button.count() == 0:
            return False
        button.last.scroll_into_view_if_needed(timeout=5000)
        button.last.click(timeout=10_000)
        return True
    except PlaywrightError:
        return False


def _body_text(page: Page) -> str:
    return page.inner_text("body", timeout=3000)[:30000]


@dataclass(frozen=True)
class FormPage:
    """The form page as loaded, before anything was submitted. A confirmation must differ
    from this: text that was already on the page (a job ad's "thank you for applying")
    never counts."""

    url: str
    had_submit_button: bool
    text_already_matched: bool
    url_already_matched: bool


def snapshot_form(page: Page) -> FormPage:
    try:
        text = _body_text(page)
        buttons = _submit_buttons(page).count()
    except PlaywrightError:
        text, buttons = "", 0
    return FormPage(
        url=page.url,
        had_submit_button=buttons > 0,
        text_already_matched=bool(CONFIRM_RE.search(text)),
        url_already_matched=bool(CONFIRM_URL_RE.search(page.url)),
    )


def submitted(page: Page, form: FormPage) -> bool:
    """True only on real evidence that the application went through:
    - the URL became a thanks/confirmation URL (and wasn't one before), or
    - the Submit button we saw is gone AND the page now says the application was received
      AND that wording wasn't on the form page already.
    A form without a recognisable Submit button can only be confirmed by URL.
    """
    try:
        if not form.url_already_matched and CONFIRM_URL_RE.search(page.url):
            return True
        if not form.had_submit_button or form.text_already_matched:
            return False
        if _submit_buttons(page).count() > 0:
            return False
        return bool(CONFIRM_RE.search(_body_text(page)))
    except PlaywrightError:
        return False


def wait_for_confirmation(page: Page, form: FormPage, timeout_s: float, poll_s: float = 2.0) -> str:
    """'confirmed', 'closed' (the user closed the tab: skip) or 'timeout'."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if page.is_closed():
            return "closed"
        if submitted(page, form):
            return "confirmed"
        try:
            page.wait_for_timeout(poll_s * 1000)
        except PlaywrightError:
            return "closed"
    return "timeout"
