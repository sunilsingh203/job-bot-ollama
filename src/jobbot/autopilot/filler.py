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

from jobbot.autopilot.answers import AnswerBank, Question, real_options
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
# A question of any field type that asks you to accept a legal text: left for you, never
# answered from profile.yaml or the answer bank ("AWS certification?" is not one of them).
LEGAL_RE = re.compile(
    r"privacy|gdpr|consent|terms (and|&) conditions|terms of (use|service)"
    r"|data (processing|protection|retention)|attest|\bcertify\b|acknowledg",
    re.IGNORECASE,
)

# (label regex, answer key). First match wins. Keys are resolved by `ProfileAnswers.value`.
# NO_ANSWER rules come first: questions that look like a profile field but are not about it
# ("How did you hear about us? (LinkedIn...)", "Emergency contact number", "Referrer name").
NO_ANSWER = "_none"
FIELD_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.IGNORECASE), key)
    for p, key in [
        (r"how did you (hear|find|learn|come)|\breferr|emergency|source of", NO_ANSWER),
        (r"\bfirst\s*name|given name", "first_name"),
        (r"\blast\s*name|surname|family name", "last_name"),
        (
            r"^\s*(full\s+|your\s+)?name\s*[*✱]?\s*$|^full (legal )?name|^legal name"
            r"|candidate name",
            "name",
        ),
        (r"e-?mail", "email"),
        (r"phone|mobile|contact number", "phone"),
        (r"^\s*linked\s*in\b|linked\s*in.{0,15}(url|profile|link)", "linkedin_url"),
        (r"git\s*hub|stack overflow", "github_url"),
        (r"portfolio|personal (web)?site|^\s*website", "portfolio_url"),
        (  # the field itself, not "...worked with your current employer?" questions
            r"^\s*(current|present) (company|employer|organi[sz]ation)( name)?\s*\??\s*[*✱]?\s*$"
            r"|^org\b",
            "current_company",
        ),
        (r"current (job )?title|current (role|designation)", "current_title"),
        (r"notice period|how soon can you (join|start)|earliest start", "notice_period"),
        (r"current (fixed |annual |total )?(ctc|salary|compensation)|present ctc", "current_ctc"),
        (
            r"expected (fixed |annual |total )?(ctc|salary|compensation)|salary expectation"
            r"|desired salary",
            "expected_ctc",
        ),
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
            r"current (job |work )?(location|city)|where are you (currently )?(based|located)"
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
      el.closest('fieldset') || el.closest('[role="radiogroup"], [role="group"]') ||
      el.closest('[class*="question" i]') ||
      el.closest('[class*="form-group" i], [class*="field" i]');
  const LABEL_SEL = '.application-label, legend, label, .text';
  const STAR = /[*✱]\s*$/;
  // A required marker: "*" / "✱" in the text, or drawn by CSS (label::after { content: "*" }).
  function starred(node) {
    if (!node) return false;
    if (STAR.test(clean(node.innerText))) return true;
    for (const pseudo of ['::after', '::before']) {
      const c = getComputedStyle(node, pseudo).content || '';
      if (/[*✱]/.test(c)) return true;
    }
    return false;
  }
  function labelNode(el) {
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) return l;
    }
    const plain = !['radio', 'checkbox'].includes(el.type) && el.tagName !== 'SELECT';
    if (plain && el.closest('label')) return el.closest('label');
    return null;
  }
  function labelOf(el) {
    let t = '';
    const n = labelNode(el);
    if (n) t = n.innerText;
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
  // The visible text of one radio/checkbox option (Lever wraps each in its own <label>).
  function optionOf(el) {
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l && clean(l.innerText)) return clean(l.innerText);
    }
    const wrap = el.closest('label');
    if (wrap && clean(wrap.innerText)) return clean(wrap.innerText);
    return clean(el.getAttribute('aria-label') || el.value || '');
  }
  function groupLabelNode(el) {
    const q = container(el);
    return q ? q.querySelector('.application-label, legend, label:not(:has(input)), .text') : null;
  }
  function groupLabel(el) {
    const q = container(el);
    if (!q) return labelOf(el);
    const lab = groupLabelNode(el);
    return clean((lab || q).innerText);
  }
  function isRequired(el, isChoice) {
    if (el.required || el.getAttribute('aria-required') === 'true') return true;
    const q = container(el);
    if (q && (q.getAttribute('aria-required') === 'true' ||
              q.querySelector('[aria-required="true"], [required]') ||
              /\brequired\b/i.test(q.className || ''))) return true;
    if (isChoice) return starred(groupLabelNode(el));
    return starred(labelNode(el)) || STAR.test(labelOf(el));
  }
  // A <select> still on its placeholder ("Select...", often with no value attribute, so
  // el.value is the placeholder text) counts as empty.
  const PLACEHOLDER = /^\s*(select|choose|--|please)/i;
  function valueOf(el) {
    if (el.tagName === 'SELECT') {
      const opt = el.options[el.selectedIndex];
      if (el.selectedIndex < 0 || !opt || !opt.value || PLACEHOLDER.test(opt.text)) return '';
    }
    return el.value || '';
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
      option: isChoice ? optionOf(el) : '',
      required: isRequired(el, isChoice),
      value: isChoice ? (el.checked ? 'checked' : '') : valueOf(el),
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
    questions: list[Question] = field(default_factory=list)  # for the answer bank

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
    """Answers from profile.yaml and your saved answers (data/answers.yaml) only. Returns None
    when there is no answer: jobbot never makes one up."""

    def __init__(self, profile: Profile, bank: AnswerBank | None = None) -> None:
        self.p = profile
        self.bank = bank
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

    def answer(self, label: str, options: list[str] | None = None) -> str | None:
        """Your saved answer to exactly this question (and options) first, then profile.yaml
        `custom_answers`, then the profile fields."""
        if self.bank is not None:
            saved = self.bank.get(label, options)
            if saved is not None:
                return saved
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


def fill_form(
    page: Page,
    answers: ProfileAnswers,
    resume: Path,
    notify: Notify,
    fields: list[Field] | None = None,
) -> FillResult:
    """Fill the form's fields (`fields`: already collected with `collect_fields`)."""
    result = FillResult()
    fields = collect_fields(page) if fields is None else fields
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
            if f.type not in ("radio", "checkbox") and LEGAL_RE.search(f.label):
                # consent / attestation as a dropdown or text field: never answered by the bot,
                # never saved in the answer bank
                if f.value.strip():
                    continue
                if f.required:
                    result.unanswered.append(f"{f.label} (consent: answer it yourself)")
                else:
                    result.left_for_user.append(f.label)
                continue
            if f.type in ("radio", "checkbox"):
                key = f"{f.name}|{f.label}"
                if key in done_groups:
                    continue
                if (
                    f.type == "checkbox" and CONSENT_RE.search(f"{f.label} {f.option}")
                ) or LEGAL_RE.search(f.label):
                    done_groups.add(key)
                    if f.required:  # the bot never agrees to terms: the user must tick it
                        result.unanswered.append(
                            f"{f.option or f.label} (consent: tick it yourself)"
                        )
                    else:
                        result.left_for_user.append(f.option or f.label)
                    continue
                done_groups.add(key)
                group = [g for g in fields if g.type == f.type and g.name == f.name]
                ans = answers.answer(f.label, [g.option for g in group])
                if ans is None:
                    if f.required:
                        result.unanswered.append(f.label)
                        result.questions.append(_question(f, [g.option for g in group]))
                    continue
                choice = pick_option([g.option for g in group], ans)
                if choice is None:
                    if f.required:
                        result.unanswered.append(f"{f.label} (no option matches '{ans}')")
                        result.questions.append(_question(f, [g.option for g in group]))
                    continue
                target = next(g for g in group if g.option == choice)
                page.check(target.selector)
                result.filled.append(f.label)
                continue
            if f.value.strip():
                continue  # already filled (e.g. by the site's resume parser)
            ans = answers.answer(f.label, f.options if f.tag == "select" else None)
            if ans is None:
                if f.required:
                    result.unanswered.append(f.label or f.name)
                    result.questions.append(_question(f, f.options))
                continue
            if f.tag == "select":
                choice = pick_option(f.options, ans)
                if choice is None:
                    if f.required:
                        result.unanswered.append(f"{f.label} (no option matches '{ans}')")
                        result.questions.append(_question(f, f.options))
                    continue
                page.select_option(f.selector, label=choice)
            elif f.combobox:
                if not _fill_combobox(page, f, ans):
                    if f.required:
                        result.unanswered.append(f"{f.label} (no option matches '{ans}')")
                        result.questions.append(_question(f, []))
                    continue
            else:
                if not _type_and_check(page, f, ans):
                    if f.required:
                        result.unanswered.append(f"{f.label} (the page cleared the answer)")
                    continue
            result.filled.append(f.label)
        except PlaywrightError as e:
            result.errors.append(f"{f.label or f.name}: {str(e).splitlines()[0][:120]}")
    return result


def _question(f: Field, options: list[str]) -> Question:
    """A required field with no answer, for the answer bank (placeholder options dropped)."""
    kind = "combobox" if f.combobox else ("textarea" if f.tag == "textarea" else f.type)
    if f.tag == "select":
        kind = "select"
    return Question(label=f.label or f.name, kind=kind, options=real_options(options))


_LOCATION_LABEL = re.compile(r"location|city", re.IGNORECASE)
_SUGGESTIONS = (
    "[role='option']:visible, .dropdown-location:visible, .pac-container .pac-item:visible"
)


def _type_and_check(page: Page, f: Field, answer: str) -> bool:
    """Type the answer, pick from a suggestion list if the field opens one (city fields),
    then read the value back: a field the page cleared again is not "filled"."""
    if not _LOCATION_LABEL.search(f.label):
        page.fill(f.selector, answer)
    else:
        # Suggestion lists (Lever, Google Places) open only on real key presses.
        city = answer.split(",")[0].strip()
        box = page.locator(f.selector)
        box.fill("")
        box.press_sequentially(city, delay=80)
        page.wait_for_timeout(1500)
        city = city.lower()
        suggestions = page.locator(_SUGGESTIONS)
        texts = [t.strip() for t in suggestions.all_inner_texts()]
        hit = next((k for k, t in enumerate(texts) if t.lower().startswith(city)), None)
        if hit is not None:
            suggestions.nth(hit).click(timeout=5000)
            page.wait_for_timeout(500)
        else:  # a plain text field: the full answer ("Pune, India")
            box.fill(answer)
    page.locator(f.selector).blur()
    page.wait_for_timeout(300)
    return bool(page.input_value(f.selector).strip())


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
    options.nth(texts.index(choice)).click(timeout=5000)
    return True


def apply_url(platform: str, url: str, job_key: str | None = None) -> str:
    """The page that holds the application form.

    Greenhouse job URLs often lead to the company's own careers site, where the form sits
    in an iframe (or is missing). Greenhouse's own embed page always has the form.
    """
    if platform == "greenhouse" and job_key and ":" in job_key:
        slug, _, job_id = job_key.partition(":")
        if re.fullmatch(r"[A-Za-z0-9_-]+", slug) and job_id.isdigit():
            return f"https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={job_id}"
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
    confirm_snippets: frozenset[str]  # "thank you" wording already on the form page
    url_already_matched: bool


def confirm_snippets(text: str) -> frozenset[str]:
    """Each confirmation phrase with a little of the text around it. A phrase in the same
    place as before (the job ad's own "thank you for applying") gives the same snippet; a new
    thank-you message gives a new one."""
    flat = " ".join(text.split()).lower()
    return frozenset(flat[max(0, m.start() - 40) : m.end() + 40] for m in CONFIRM_RE.finditer(flat))


def snapshot_form(page: Page) -> FormPage:
    try:
        text = _body_text(page)
        buttons = _submit_buttons(page).count()
    except PlaywrightError:
        text, buttons = "", 0
    return FormPage(
        url=page.url,
        had_submit_button=buttons > 0,
        confirm_snippets=confirm_snippets(text),
        url_already_matched=bool(CONFIRM_URL_RE.search(page.url)),
    )


def submitted(page: Page, form: FormPage) -> bool:
    """True only on real evidence that the application went through:
    - the URL became a thanks/confirmation URL (and wasn't one before), or
    - the Submit button we saw is gone AND the page shows confirmation wording that was
      not on the form page before (a job ad's own "thank you" never counts).
    A form without a recognisable Submit button can only be confirmed by URL.
    """
    try:
        if not form.url_already_matched and CONFIRM_URL_RE.search(page.url):
            return True
        if not form.had_submit_button or _submit_buttons(page).count() > 0:
            return False
        return bool(confirm_snippets(_body_text(page)) - form.confirm_snippets)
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
