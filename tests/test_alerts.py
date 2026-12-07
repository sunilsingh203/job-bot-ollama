"""Job-alert emails -> jobs, company-board matching, Gmail access. No network, no real mail.

Sample emails follow the formats documented by public parsers (research 2026-12-06):
LinkedIn alerts link linkedin.com/comm/jobs/view/<id> with "Company · Location (Mode)";
Indeed links carry jk=<16 hex>, sometimes wrapped or opaque; Naukri links end in a long id.
"""

from __future__ import annotations

import json
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import pytest

from jobbot.autopilot import gmail as gm
from jobbot.autopilot.alerts import has_job_links, ingest, parse_alert, unwrap
from jobbot.autopilot.fetch import Relevance
from jobbot.autopilot.resolve import BoardFinder, best_match, norm_title, slug_guesses
from jobbot.autopilot.sources import Feeds
from jobbot.config import AutopilotSettings
from jobbot.db import JobStore
from jobbot.models import Job

LI = "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>"
INDEED = "Indeed <donotreply@jobalert.indeed.com>"
NAUKRI = "Naukri <naukrialerts@naukri.com>"


def li_card(job_id: str, title: str, line2: str, *notes: str) -> str:
    link = f"https://www.linkedin.com/comm/jobs/view/{job_id}/?trackingId=abc%3D%3D&refId=x&trk=eml"
    extra = "".join(f"<p>{n}</p>" for n in notes)
    return f"""
    <table><tr><td><a href="{link}-company_logo"><img alt="logo"></a></td>
    <td><a href="{link}-jobcard_body">{title}</a><p>{line2}</p>{extra}</td></tr></table>"""


LINKEDIN_HTML = f"""<html><body><h1>Your job alert for java developer</h1>
{li_card("4466756970", "Java Developer", "Acme Corp · Bengaluru, Karnataka, India (Hybrid)",
         "Actively recruiting", "Easy Apply")}
{li_card("4466756971", "Software Engineer I", "Zeta · Pune, Maharashtra, India (On-site)")}
<a href="https://www.linkedin.com/comm/jobs/search?keywords=java">See all jobs</a>
<a href="https://www.linkedin.com/e/unsubscribe?x=1">Unsubscribe</a></body></html>"""  # fmt: skip

INDEED_HTML = """<html><body>
<table><tr><td>
 <a href="https://in.indeed.com/rc/clk/dl?jk=0123456789abcdef&from=ja&qd=x">Backend Developer</a>
 <div>Acme - Pune, Maharashtra</div><div>₹5,00,000 - ₹8,00,000 a year</div>
 <div>Easily apply</div><div>Build APIs in Java and Spring.</div><div>2 days ago</div>
</td></tr></table>
<table><tr><td>
 <a href="https://www.google.com/url?q=QWRAPPED&sa=D">Junior Java Engineer</a>
 <div>Beta Labs - Hyderabad, Telangana</div>
</td></tr></table>
<table><tr><td>
 <a href="https://engage.indeed.com/f/a/Zm9vYmFy~~/AAAA">DevOps Engineer</a>
 <div>Gamma Tech - Chennai, Tamil Nadu</div>
</td></tr></table>
<p>Do not share this email</p></body></html>""".replace(
    "QWRAPPED",
    quote(quote("https://in.indeed.com/viewjob?jk=fedcba9876543210&from=ja", safe=""), safe=""),
)

INDEED_TEXT = """3 new jobs for java - Pune

Backend Developer
Acme - Pune, Maharashtra
Easily apply
https://in.indeed.com/rc/clk?jk=0123456789abcdef&from=ja

Platform Engineer
Delta - Bengaluru, Karnataka
https://in.indeed.com/rc/clk?jk=aaaaaaaaaaaaaaaa&from=ja
"""

NAUKRI_HTML = """<html><body><table><tr><td>
<a href="https://www.google.com/url?q=https%3A%2F%2Fwww.naukri.com%2Fjob-listings-java-developer-acme-pune-0-to-2-years-011026501721%3Fsrc%3Djobalert">Java Developer</a>
<div>Acme Software</div><div>0-2 Yrs</div><div>3-6 Lacs PA</div><div>Pune</div>
</td></tr></table></body></html>"""  # noqa: E501


# ------------------------------------------------------------------ parsing


def test_linkedin_alert_cards():
    jobs = parse_alert(LINKEDIN_HTML, LI)
    assert [j.job_id for j in jobs] == ["4466756970", "4466756971"]
    a, b = jobs
    assert (a.title, a.company, a.location, a.work_mode) == (
        "Java Developer",
        "Acme Corp",
        "Bengaluru, Karnataka, India",
        "Hybrid",
    )
    assert a.easy_apply and not b.easy_apply
    assert a.link == "https://www.linkedin.com/jobs/view/4466756970/"
    assert b.company == "Zeta" and b.work_mode == "On-Site"


def test_linkedin_application_emails_are_not_alerts():
    assert parse_alert(LINKEDIN_HTML, "LinkedIn <jobs-noreply@linkedin.com>") == []


def test_indeed_alert_with_wrapped_and_opaque_links():
    jobs = {j.title: j for j in parse_alert(INDEED_HTML, INDEED)}
    assert set(jobs) == {"Backend Developer", "Junior Java Engineer", "DevOps Engineer"}
    be = jobs["Backend Developer"]
    assert be.job_id == "0123456789abcdef" and be.company == "Acme"
    assert be.location == "Pune, Maharashtra" and "₹" in be.salary and be.easy_apply
    assert be.link == "https://in.indeed.com/viewjob?jk=0123456789abcdef"
    assert jobs["Junior Java Engineer"].job_id == "fedcba9876543210"  # unwrapped twice
    opaque = jobs["DevOps Engineer"]
    assert opaque.job_id.startswith("h") and len(opaque.job_id) == 16  # stable hash id
    assert opaque.link.startswith("https://engage.indeed.com/")  # never followed
    assert opaque.company == "Gamma Tech"


def test_indeed_plain_text_fallback():
    jobs = parse_alert("", INDEED, INDEED_TEXT)
    assert [(j.title, j.company, j.job_id) for j in jobs] == [
        ("Backend Developer", "Acme", "0123456789abcdef"),
        ("Platform Engineer", "Delta", "aaaaaaaaaaaaaaaa"),
    ]


def test_naukri_link_and_card():
    (job,) = parse_alert(NAUKRI_HTML, NAUKRI)
    assert job.job_id == "011026501721"
    assert job.link == (
        "https://www.naukri.com/job-listings-java-developer-acme-pune-0-to-2-years-011026501721"
    )
    assert job.company == "Acme Software" and "Lacs" not in job.company


def test_unknown_sender_and_guard():
    assert parse_alert(LINKEDIN_HTML, "someone@example.com") == []
    broken = '<a href="https://www.linkedin.com/comm/jobs/view/4466756970/"><img></a>'
    assert parse_alert(broken, LI) == []
    assert has_job_links(LI, broken)


def test_unwrap_finds_nested_targets():
    inner = "https://in.indeed.com/viewjob?jk=0123456789abcdef"
    href = "https://t.example.com/c?u=" + quote(quote(inner, safe=""), safe="")
    assert inner in unwrap(href)


def test_stub_job_is_manual_and_says_where_it_came_from():
    (a, _) = parse_alert(LINKEDIN_HTML, LI)
    stub = a.stub()
    assert stub.platform == "linkedin" and stub.job_key == "4466756970"
    assert stub.easy_apply is False
    assert "linkedin job alert email" in stub.description.lower()
    assert stub.location == "Bengaluru, Karnataka, India (Hybrid)"


# ------------------------------------------------------------------ company-board matching


def test_slug_guesses_and_titles():
    assert slug_guesses("Acme Technologies Pvt. Ltd.")[0] == "acme"
    assert slug_guesses("Sarvam AI")[:2] == ["sarvamai", "sarvam-ai"]
    assert norm_title("Java Developer (Remote) - Bengaluru") == "java developer"


def test_best_match_needs_a_close_title():
    postings = [
        Job(title="Senior Java Developer", location="Pune", description="x"),
        Job(title="Java Developer", location="Bengaluru, India", description="x"),
    ]
    assert best_match(postings, "Java Developer - Hybrid").location == "Bengaluru, India"
    assert best_match(postings, "Data Scientist") is None


def fake_feeds(routes: dict[str, object]) -> Feeds:
    def handler(request: httpx.Request) -> httpx.Response:
        for prefix, body in routes.items():
            if str(request.url).startswith(prefix):
                return httpx.Response(200, content=json.dumps(body).encode())
        return httpx.Response(404)

    return Feeds(delay_s=0, client=httpx.Client(transport=httpx.MockTransport(handler)))


LEVER_ACME = [
    {
        "id": "abc",
        "text": "Java Developer",
        "categories": {"location": "Bengaluru"},
        "country": "IN",
        "descriptionPlain": "Spring Boot services. 0-2 years.",
        "hostedUrl": "https://jobs.lever.co/acme/abc",
    }
]


def test_board_finder_probes_once_and_caches(tmp_path):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if str(request.url).startswith("https://api.lever.co/v0/postings/acme"):
            return httpx.Response(200, content=json.dumps(LEVER_ACME).encode())
        return httpx.Response(404)

    feeds = Feeds(delay_s=0, client=httpx.Client(transport=httpx.MockTransport(handler)))
    finder = BoardFinder(feeds, tmp_path, {})
    hit = finder.find("Acme Corp", "Java Developer")
    assert hit is not None and hit.platform == "lever" and hit.job_key == "acme:abc"
    finder.save()
    again = BoardFinder(feeds, tmp_path, {})
    n = len(calls)
    assert again.board_for("Acme Corp").slug == "acme"  # from the cache file
    assert len(calls) == n
    assert BoardFinder(feeds, tmp_path, {}).board_for("Nobody Ltd") is None


# ------------------------------------------------------------------ ingest


@pytest.fixture
def store(tmp_path):
    with JobStore(tmp_path / "jobs.db") as s:
        yield s


def msg(sender: str, html: str, text: str = "", subject: str = "alert") -> gm.Message:
    return gm.Message(id="1", sender=sender, subject=subject, date="", html=html, text=text)


def test_ingest_matches_company_form_or_stores_manual_stub(store, tmp_path):
    feeds = fake_feeds({"https://api.lever.co/v0/postings/acme": LEVER_ACME})
    finder = BoardFinder(feeds, tmp_path, {})
    rel = Relevance(AutopilotSettings())
    stats = ingest([msg(LI, LINKEDIN_HTML)], store, rel, finder, notify=lambda m: None)
    assert (stats.jobs, stats.on_company_form, stats.manual) == (2, 1, 1)
    company_job = store.get_by_key("lever", "acme:abc")
    assert company_job["status"] == "new" and company_job["easy_apply"] == 1
    assert store.get_by_key("linkedin", "4466756970")["status"] == "duplicate"
    stub = store.get_by_key("linkedin", "4466756971")
    assert stub["status"] == "new" and stub["easy_apply"] == 0
    again = ingest([msg(LI, LINKEDIN_HTML)], store, rel, finder, notify=lambda m: None)
    assert again.known == 2 and again.manual == 0


def test_ingest_filters_titles_and_reports_unreadable_emails(store):
    html = li_card("4466756999", "Senior Staff Engineer", "Acme · Pune, India")
    broken = '<a href="https://www.linkedin.com/comm/jobs/view/4466756970/"><img></a>'
    rel = Relevance(AutopilotSettings())
    stats = ingest([msg(LI, html), msg(LI, broken, subject="odd")], store, rel, None,
                   notify=lambda m: None)  # fmt: skip
    assert stats.filtered == 1
    assert store.get_by_key("linkedin", "4466756999")["status"] == "filtered_out"
    assert any("could not read the jobs" in e for e in stats.errors)


def test_close_unreviewed_only_touches_fresh_rows(store):
    job = Job(platform="linkedin", job_key="1", title="Dev", description="d")
    store.upsert_listing(job, snippet=None, search_name="x")
    row = store.get_by_key("linkedin", "1")
    store.set_description(row["id"], "d")  # now has a description: decide owns it
    assert store.close_unreviewed(row["id"], "duplicate", "x") is False
    with pytest.raises(ValueError):
        store.close_unreviewed(row["id"], "approved", "x")


# ------------------------------------------------------------------ Gmail (no network)


RAW_EMAIL = (
    b"From: LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>\r\n"
    b"Subject: Java Developer and more\r\n"
    b"MIME-Version: 1.0\r\n"
    b'Content-Type: multipart/alternative; boundary="b"\r\n\r\n'
    b"--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nJava Developer\r\n"
    b"--b\r\nContent-Type: text/html; charset=utf-8\r\n"
    b"Content-Transfer-Encoding: quoted-printable\r\n\r\n"
    b'<a href=3D"https://www.linkedin.com/comm/jobs/view/4466756970/">Java Developer</a>\r\n'
    b"--b--\r\n"
)


def test_message_from_bytes_decodes_quoted_printable():
    m = gm.message_from_bytes("x", RAW_EMAIL)
    assert "jobalerts-noreply@linkedin.com" in m.sender
    assert 'href="https://www.linkedin.com/comm/jobs/view/4466756970/"' in m.html
    assert parse_alert(m.html, m.sender, m.text)[0].job_id == "4466756970"


def _client_file(tmp_path):
    (tmp_path / gm.CLIENT_FILE).write_text(
        json.dumps({"installed": {"client_id": "cid", "client_secret": "sec"}}), encoding="utf-8"
    )


def test_connect_runs_the_loopback_login(tmp_path):
    _client_file(tmp_path)
    seen: dict[str, str] = {}

    def browser(url: str) -> None:  # plays the user: Google redirects back with a code
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        seen.update(q)
        target = f"{q['redirect_uri']}/?code=CODE&state={q['state']}"
        threading.Thread(target=lambda: httpx.get(target, timeout=10), daemon=True).start()

    def token(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        assert form["code"] == ["CODE"] and form["code_verifier"][0]
        return httpx.Response(
            200, json={"access_token": "A", "refresh_token": "R", "expires_in": 3600}
        )

    http = httpx.Client(transport=httpx.MockTransport(token))
    gm.connect(tmp_path, open_url=browser, http=http, notify=lambda m: None)
    assert seen["scope"] == gm.SCOPE and seen["code_challenge_method"] == "S256"
    assert seen["redirect_uri"].startswith("http://127.0.0.1:")
    saved = json.loads((tmp_path / gm.TOKEN_FILE).read_text(encoding="utf-8"))
    assert saved["refresh_token"] == "R"


def test_gmail_refreshes_token_and_reads_raw_messages(tmp_path):
    import base64

    _client_file(tmp_path)
    (tmp_path / gm.TOKEN_FILE).write_text(
        json.dumps({"access_token": "old", "refresh_token": "R", "expires_at": time.time() - 5}),
        encoding="utf-8",
    )
    raw = base64.urlsafe_b64encode(RAW_EMAIL).decode().rstrip("=")

    def api(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(gm.TOKEN_URL):
            return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})
        assert request.headers["Authorization"] == "Bearer new"
        if "/messages/m1" in url:
            assert "format=raw" in url
            return httpx.Response(200, json={"id": "m1", "raw": raw})
        assert "label%3Ajobbot-alerts" in url or "label:jobbot-alerts" in url
        return httpx.Response(200, json={"messages": [{"id": "m1"}]})

    with gm.Gmail(tmp_path, http=httpx.Client(transport=httpx.MockTransport(api))) as g:
        (m,) = list(g.messages("label:jobbot-alerts newer_than:14d"))
    assert m.subject == "Java Developer and more"


def test_gmail_not_connected_says_what_to_do(tmp_path):
    _client_file(tmp_path)
    with pytest.raises(gm.GmailError, match="--connect"):
        gm.Gmail(tmp_path)
    with pytest.raises(gm.GmailError, match="Desktop app"):
        gm.load_client(tmp_path / "nowhere")


def test_eml_folder(tmp_path):
    (tmp_path / "a.eml").write_bytes(RAW_EMAIL)
    (m,) = list(gm.read_eml_dir(tmp_path))
    assert m.id == "a.eml" and "linkedin" in m.sender
