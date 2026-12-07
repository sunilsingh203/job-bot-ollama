"""Settings and profile loading. All YAML files are validated with pydantic."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
RESUMES_DIR = PROJECT_ROOT / "resumes"
DATA_DIR = PROJECT_ROOT / "data"
PROFILE_PATH = PROJECT_ROOT / "profile.yaml"


class ConfigError(RuntimeError):
    """A config/data file is missing or invalid. The message tells the user how to fix it."""


class LLMSettings(BaseModel):
    base_url: str = "http://localhost:11434"
    model: str = "gpt-oss:20b"
    temperature: float = 0.0
    num_ctx: int = 8192
    # gpt-oss takes "low" | "medium" | "high"; most other models take true/false; None = omit.
    think: str | bool | None = "low"
    timeout_s: float = 600
    max_jd_chars: int = 6000


class MatchingSettings(BaseModel):
    min_score_to_apply: int = 60
    experience_tolerance_years: float = 2.0
    senior_title_min_experience: float = 4.0
    senior_title_keywords: list[str] = Field(
        default_factory=lambda: [
            "senior",
            "sr",
            "lead",
            "principal",
            "staff",
            "architect",
            "manager",
            "head",
            "director",
            "vp",
        ]
    )
    mnc_min_employees: int = 1000
    blacklist_companies: list[str] = Field(default_factory=list)
    blacklist_keywords: list[str] = Field(default_factory=list)


class BrowserSettings(BaseModel):
    # Always headed (never headless): the user must be able to see and solve challenges.
    channel: str = "chrome"  # installed Google Chrome
    profile_dir: Path = PROJECT_ROOT / "browser_profile"
    # Seconds to wait for the user to solve a Cloudflare check / sign in before giving up.
    human_wait_timeout_s: float = 300
    # Newest failure snapshot sets (.png + .html) kept in <data_dir>/screenshots/.
    screenshots_keep: int = Field(default=50, ge=1)
    # Optional path to chrome.exe for the plain (non-automated) sign-in window of `jobbot login`.
    # Unset: auto-detect the standard Windows install paths. Must be the same browser as
    # `channel`. Checked only when `jobbot login` uses it, so other commands work without it.
    chrome_path: Path | None = None


class ScanSettings(BaseModel):
    base_url: str = "https://in.indeed.com"
    delay_min_s: float = 2.5  # random pause between actions (clicks, page loads)
    delay_max_s: float = 6.0
    max_new_jobs_per_run: int = 80  # stop fetching descriptions after this many new jobs


# Allowed ports for `jobbot dashboard` (config and --port): no privileged ports.
DASHBOARD_PORT_MIN = 1024
DASHBOARD_PORT_MAX = 65535


class DashboardSettings(BaseModel):
    # `jobbot dashboard` serves on 127.0.0.1 only; this is the port.
    port: int = Field(default=8501, ge=DASHBOARD_PORT_MIN, le=DASHBOARD_PORT_MAX)
    list_limit: int = Field(default=200, ge=1)  # max rows shown per tab (no paging)


class AutopilotSettings(BaseModel):
    """Experiment (2026-12-06): job feeds + company-form filler. See features/autopilot."""

    # Feeds that `jobbot auto fetch` reads. Company boards come from config/companies.yaml.
    sources: list[str] = Field(
        default_factory=lambda: [
            "greenhouse",
            "lever",
            "ashby",
            "smartrecruiters",
            "keka",
            "himalayas",
            "remotive",
            "remoteok",
            "jobicy",
            "weworkremotely",
            "openapply",
        ]
    )
    # Source "openapply" (the open-apply-jobs daily snapshot): which job systems to read.
    # Greenhouse/Lever/Ashby jobs can be auto-filled; the others go to your manual list.
    dataset_platforms: list[str] = Field(
        default_factory=lambda: [
            "greenhouse",
            "lever",
            "ashby",
            "workday",
            "smartrecruiters",
            "rippling",
            "gem",
        ]
    )
    # Skip dataset postings older than this many days (evergreen ads, ghost jobs). None = keep.
    dataset_max_age_days: int | None = Field(default=60, ge=1)
    # A job is kept only if its title matches one of these (case-insensitive regex) ...
    title_include: list[str] = Field(
        default_factory=lambda: [
            r"\bsoftware\b",
            r"\bdeveloper\b",
            r"\bsde\b",
            r"\bengineer\b.*\b(backend|back-end|java|platform|cloud|devops|software|full.?stack)",
            r"\b(backend|back-end|java|devops|cloud|site reliability|reliability|sre|full.?stack"
            r"|platform|data|sdk|infrastructure|infra|qa|test|automation|forward deployed"
            r"|python|golang|go)\b.*engineer",
            r"\bjava\b",
            r"\bdevops\b",
            # interns / freshers only in tech roles ("Legal Intern" is not a fit)
            r"\b(software|sde|developer|engineer\w*|backend|java|devops|cloud|tech\w*)\b.*"
            r"\b(graduate|new grad|fresher|trainee|intern(ship)?)\b",
            r"\b(graduate|new grad|fresher|trainee|intern(ship)?)\b.*"
            r"\b(software|sde|developer|engineer\w*|backend|java|devops|cloud|tech\w*)\b",
        ]
    )
    # ... and none of these.
    title_exclude: list[str] = Field(
        default_factory=lambda: [
            r"\b(senior|sr\.?|staff|principal|lead|manager|head|director|architect|vp)\b",
            r"\b(sales|account executive|recruiter|marketing|designer|android|ios)\b",
            # levels above entry for ~1 year of experience (edit if you grow!)
            r"\b(sde|swe|engineer|developer)\s*[-–]?\s*(ii|iii|iv|v|2|3|4|5)\b",
            r"\b(expert|intermediate|engineering management)\b",
            r"\b([3-9]|1\d)\s*[-–+]\s*\d*\s*(years|yrs)",  # "6-12 years" in the title
            # not software development, even if called "developer"
            r"\b(content|training|academic|instructional|business|wordpress|magento|shopify"
            r"|salesforce|appian|servicenow|sap)\s+developer\b",
            r"\b(talent|legal|recruit\w*|customer support|support|content|product manag\w*"
            r"|hr|finance|accounting|operations|audit)\b.*\b(intern|trainee)\b",
            # a country other than India in the title: "Intern 2027 (USA)"
            r"\((usa|us|u\.s\.|uk|canada|emea|latam|europe|turkey|mexico|brazil)\b",
        ]
    )
    # Location kept if it mentions one of these, or the job is remote and open to the country.
    locations_include: list[str] = Field(
        default_factory=lambda: [
            "india",
            "bengaluru",
            "bangalore",
            "hyderabad",
            "pune",
            "chennai",
            "mumbai",
            "gurugram",
            "gurgaon",
            "noida",
            "delhi",
            "kolkata",
            "ahmedabad",
            "kochi",
            "jaipur",
            "indore",
            "coimbatore",
            "thiruvananthapuram",
            "trivandrum",
            "chandigarh",
        ]
    )
    remote_worldwide_ok: bool = True  # keep "Remote - anywhere/worldwide/APAC" jobs
    request_delay_s: float = Field(default=1.0, ge=0.2)  # pause between feed requests (be polite)
    max_new_per_run: int = Field(
        default=300, ge=1
    )  # cap on new jobs stored per `jobbot auto fetch`
    # Jobs the LLM scores at or above this are approved without the dashboard. None = always
    # review by hand in the dashboard.
    auto_approve_min_score: int | None = Field(default=None, ge=0, le=100)
    # The filler clicks Submit itself only when this is true (CLAUDE.md rule 1: default false).
    auto_submit: bool = False
    daily_apply_limit: int = Field(default=25, ge=0)  # forms filled per day by `jobbot auto apply`
    # Attended mode: how long the filler waits for you to click Submit.
    submit_wait_s: int = Field(default=600, ge=10)
    # After the bot clicks Submit: how long to wait for the thank-you page.
    confirm_wait_s: int = Field(default=60, ge=5)
    profile_dir: Path = Path("browser_profile_ats")  # Chrome profile for company forms
    # Job-alert emails (LinkedIn / Indeed / Naukri / Wellfound) read from your own Gmail.
    alerts_query: str = "label:jobbot-alerts newer_than:14d"
    alerts_max: int = Field(default=200, ge=1)
    alerts_find_company_form: bool = True  # look for the same job on the company's ATS board


class Settings(BaseModel):
    llm: LLMSettings = Field(default_factory=LLMSettings)
    matching: MatchingSettings = Field(default_factory=MatchingSettings)
    browser: BrowserSettings = Field(default_factory=BrowserSettings)
    scan: ScanSettings = Field(default_factory=ScanSettings)
    dashboard: DashboardSettings = Field(default_factory=DashboardSettings)
    autopilot: AutopilotSettings = Field(default_factory=AutopilotSettings)
    resumes_dir: Path = RESUMES_DIR
    data_dir: Path = DATA_DIR
    config_dir: Path = CONFIG_DIR


class Search(BaseModel):
    name: str
    query: str
    location: str = "India"
    max_pages: int = 2
    fromage: int | None = 3
    sort: str = "date"
    extra_params: dict[str, str] = Field(default_factory=dict)  # raw Indeed URL params


def load_searches(config_dir: Path) -> list[Search]:
    path = config_dir / "searches.yaml"
    if not path.exists():
        raise ConfigError(f"{path} not found. Add your Indeed searches there.")
    data = read_yaml(path)
    defaults = data.get("defaults") or {}
    entries = data.get("searches") or []
    if not isinstance(defaults, dict):
        raise ConfigError(f"Invalid {path}: `defaults` must be a mapping.")
    if not isinstance(entries, list) or not all(isinstance(s, dict) for s in entries):
        raise ConfigError(f"Invalid {path}: `searches` must be a list of mappings.")
    try:
        searches = [Search.model_validate({**defaults, **s}) for s in entries]
    except ValidationError as e:
        raise ConfigError(f"Invalid {path}:\n{e}") from e
    if not searches:
        raise ConfigError(f"No searches defined in {path}.")
    names = [s.name for s in searches]
    if len(names) != len(set(names)):
        raise ConfigError(f"Duplicate search names in {path}.")
    return searches


class Profile(BaseModel):
    """The candidate's facts. Extra keys are kept for form answers in later steps."""

    model_config = ConfigDict(extra="allow")

    name: str = ""
    total_experience_years: float
    current_location: str = ""
    preferred_locations: list[str] = Field(default_factory=list)
    open_to_remote: bool = True
    open_to_relocate: bool = True
    notice_period_days: int | None = None
    current_ctc_lpa: float | None = None
    expected_ctc_lpa: float | None = None


def read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"Invalid YAML in {path}: {e}") from e
    return data or {}


def load_settings(path: Path | None = None) -> Settings:
    path = path or CONFIG_DIR / "settings.yaml"
    try:
        settings = Settings.model_validate(read_yaml(path)) if path.exists() else Settings()
    except ValidationError as e:
        raise ConfigError(f"Invalid {path}:\n{e}") from e
    # Relative paths in settings.yaml are relative to the project root.
    for field in ("resumes_dir", "data_dir", "config_dir"):
        value: Path = getattr(settings, field)
        if not value.is_absolute():
            setattr(settings, field, PROJECT_ROOT / value)
    if not settings.browser.profile_dir.is_absolute():
        settings.browser.profile_dir = PROJECT_ROOT / settings.browser.profile_dir
    if not settings.autopilot.profile_dir.is_absolute():
        settings.autopilot.profile_dir = PROJECT_ROOT / settings.autopilot.profile_dir
    chrome_path = settings.browser.chrome_path
    if chrome_path is not None and not chrome_path.is_absolute():
        settings.browser.chrome_path = PROJECT_ROOT / chrome_path
    # `jobbot --model X ...` sets this to compare models without editing settings.yaml.
    if model := os.environ.get("JOBBOT_MODEL"):
        settings.llm.model = model
    return settings


def load_profile(path: Path = PROFILE_PATH) -> Profile:
    if not path.exists():
        raise ConfigError(
            f"{path} not found. Copy profile.example.yaml to profile.yaml and fill it in."
        )
    return Profile.model_validate(read_yaml(path))


def load_mnc_list(config_dir: Path) -> list[str]:
    path = config_dir / "mnc_companies.txt"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
