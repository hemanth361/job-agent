"""Telegram digest: message format, splitting, delivery retries, token redaction, CLI and worker alert."""
import json
from pathlib import Path

import pytest
import requests
from test_agent import job

from jobagent.__main__ import main
from jobagent.pipeline import run
from jobagent.telegram import MAX_CHARS, Telegram, TelegramError, format_alert, format_digest, split

EXAMPLE = Path(__file__).parent.parent / "profile.example.yaml"
TOKEN = "123456:SECRET-test-token"


def digest(**over) -> dict:
    d = {"date": "2026-12-20", "found": 2079, "relevant": 107, "tailor_at": 70, "priority_at": 80,
         "n_tailor": 2, "n_priority": 1, "funded": 1, "fact_guard": 0, "skill_gaps": 2,
         "jobs": [{"score": 86, "title": "Senior SDET", "company": "Acme", "location": "Remote",
                   "url": "https://acme.example/jobs/1", "source": "greenhouse"},
                  {"score": 72.5, "title": "QA <Automation> & AI", "company": "B&B", "location": "Bengaluru",
                   "url": "https://b.example/j?a=1&b=\"2\"", "source": "lever"},
                  {"score": 55, "title": "Test Engineer", "company": "Low", "location": "Pune",
                   "url": "https://low.example", "source": "remotive"}]}
    d.update(over)
    return d


class Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload, text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def client(*responses, **kw):
    """A Telegram client whose HTTP replies are scripted; records each call and each sleep."""
    calls, slept, queue = [], [], list(responses)

    def post(url, json, timeout):
        calls.append((url, json))
        r = queue.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    return Telegram(TOKEN, "42", post=post, sleep=slept.append, **kw), calls, slept


# ---- format ----------------------------------------------------------------------------

def test_digest_lists_jobs_at_tailor_threshold_with_escaped_html():
    text = format_digest(digest())
    assert "<b>Job digest 2026-12-20</b>" in text
    assert "Found 2079 · relevant &amp; new 107 · ≥70: 2 · ≥80: 1" in text
    assert '⭐ <b>86</b> <a href="https://acme.example/jobs/1">Senior SDET</a> · Acme · Remote' in text
    assert '<b>72.5</b> <a href="https://b.example/j?a=1&amp;b=&quot;2&quot;">QA &lt;Automation&gt; &amp; AI</a>' \
        in text and "· B&amp;B ·" in text
    assert "⭐ <b>72.5" not in text and "Test Engineer" not in text  # below 70: only in digest.md
    assert "Funding signals: 1 · jobs with skill gaps: 2 (details in digest.md)" in text
    assert "fact-guard" not in text  # zero counts are left out
    assert "nothing is sent for you" in text


def test_only_web_links_become_links_and_long_titles_are_cut():
    d = digest(jobs=[{"score": 90, "title": "X" * 300, "company": "C", "location": "L",
                      "url": "javascript:alert(1)", "source": "s"}])
    text = format_digest(d)
    assert "<a " not in text and "javascript" not in text
    assert "X" * 99 + "…" in text and "X" * 100 not in text


def test_a_job_exactly_at_the_threshold_is_listed():
    jobs = [{"score": 70, "title": "Edge", "company": "C", "location": "L", "url": "https://c.example", "source": "s"}]
    assert '<b>70</b> <a href="https://c.example">Edge</a>' in format_digest(digest(jobs=jobs))


def test_more_than_ten_good_jobs_are_summarised():
    jobs = [{"score": 90 - i, "title": f"Role {i}", "company": "C", "location": "L",
             "url": f"https://c.example/{i}", "source": "s"} for i in range(14)]
    text = format_digest(digest(jobs=jobs))
    assert "Role 9<" in text and "Role 10<" not in text
    assert "…and 4 more in digest.md" in text


@pytest.mark.parametrize("jobs, expect", [
    ([], "Nothing new today."),
    ([{"score": 60, "title": "T", "company": "C", "location": "L", "url": "https://c.example", "source": "s"}],
     "Nothing new at ≥70 today. Best of the rest:\n60 <a"),
])
def test_quiet_days_still_say_so(jobs, expect):
    assert expect in format_digest(digest(jobs=jobs, n_tailor=0, n_priority=0))


def test_alert_escapes_the_error():
    text = format_alert(3, "ConnectionError: <html> down & out", "2026-12-21 09:00 Asia/Kolkata")
    assert "failed 3 times" in text and "<code>ConnectionError: &lt;html&gt; down &amp; out</code>" in text


def test_split_keeps_lines_whole_and_under_the_limit():
    lines = [f"<b>{i}</b> " + "y" * 90 for i in range(100)]
    parts = split("\n".join(lines))
    assert len(parts) == 3 and all(len(p) <= MAX_CHARS for p in parts)
    assert "\n".join(parts).split("\n") == lines
    with pytest.raises(ValueError):
        split("z" * (MAX_CHARS + 1))


# ---- delivery --------------------------------------------------------------------------

def test_send_posts_html_without_previews():
    tg, calls, _ = client(Resp(200, {"ok": True}))
    assert tg.send("hi") == 1
    url, body = calls[0]
    assert url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert body == {"chat_id": "42", "text": "hi", "parse_mode": "HTML", "disable_web_page_preview": True}


def test_rate_limit_waits_as_told_then_succeeds():
    tg, calls, slept = client(Resp(429, {"ok": False, "description": "Too Many Requests",
                                         "parameters": {"retry_after": 7}}), Resp(200, {"ok": True}))
    tg.send("hi")
    assert slept == [7.0] and len(calls) == 2


def test_rate_limit_longer_than_max_wait_fails_fast():
    tg, calls, slept = client(Resp(429, {"parameters": {"retry_after": 3600}}))
    with pytest.raises(TelegramError, match="not waiting that long"):
        tg.send("hi")
    assert slept == [] and len(calls) == 1


def test_server_errors_are_retried_then_reported():
    tg, calls, slept = client(Resp(502, text="Bad Gateway"), Resp(500, {"description": "Internal"}),
                              Resp(503, text="busy"))
    with pytest.raises(TelegramError, match="gave up after 3 attempts: HTTP 503: busy"):
        tg.send("hi")
    assert slept == [2.0, 4.0]


def test_client_errors_are_not_retried():
    tg, calls, _ = client(Resp(400, {"ok": False, "description": "Bad Request: chat not found"}))
    with pytest.raises(TelegramError, match="HTTP 400: Bad Request: chat not found"):
        tg.send("hi")
    assert len(calls) == 1


def test_token_never_appears_in_errors_or_repr():
    err = requests.ConnectionError(f"Max retries exceeded with url: /bot{TOKEN}/sendMessage")
    tg, _, _ = client(err, err, err)  # a connection error's message quotes the URL, token included
    with pytest.raises(TelegramError) as caught:
        tg.send("hi")
    assert TOKEN not in str(caught.value) and "/bot<token>/" in str(caught.value)
    tg, _, _ = client(Resp(401, {"description": f"Unauthorized {TOKEN}"}))
    with pytest.raises(TelegramError) as caught:
        tg.send("hi")
    assert TOKEN not in str(caught.value)
    assert TOKEN not in repr(tg)


def test_from_env_needs_both_values():
    assert Telegram.from_env({"TELEGRAM_BOT_TOKEN": TOKEN}) is None
    assert Telegram.from_env({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": " "}) is None
    tg = Telegram.from_env({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "42"})
    assert (tg.token, tg.chat_id) == (TOKEN, "42")


# ---- pipeline + CLI --------------------------------------------------------------------

def test_pipeline_writes_digest_json_matching_the_markdown(tmp_path):
    md = run(EXAMPLE, tmp_path, jobs=[job(), job(company="Beta", location="US only")], chain=None,
             repo_ok=lambda u: True)
    data = json.loads(md.with_suffix(".json").read_text(encoding="utf-8"))
    assert (data["found"], data["relevant"]) == (2, 2)
    assert [j["company"] for j in data["jobs"]] == ["Acme", "Beta"]  # ranked, as in the table
    assert data["n_tailor"] == sum(j["score"] >= 70 for j in data["jobs"])
    body = md.read_text(encoding="utf-8")
    assert all(f"| {j['score']:g}" in body for j in data["jobs"])
    assert "resume" not in json.dumps(data).lower()  # no file paths or resume content


def test_cli_notify_dry_run_prints_the_message(tmp_path, capsys):
    path = tmp_path / "digest.json"
    path.write_text(json.dumps(digest()), encoding="utf-8")
    main(["notify", str(tmp_path / "digest.md"), "--dry-run"])  # .md is accepted and mapped to .json
    assert "<b>Job digest 2026-12-20</b>" in capsys.readouterr().out


def test_cli_telegram_without_config_fails_before_running(monkeypatch, tmp_path):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    with pytest.raises(SystemExit, match="TELEGRAM_BOT_TOKEN"):
        main(["run", "--profile", str(EXAMPLE), "--out", str(tmp_path), "--no-llm", "--telegram"])
    assert not list(tmp_path.iterdir())  # nothing ran


def test_cli_run_sends_the_digest_and_reports_delivery_failure(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    sent = []
    monkeypatch.setattr(Telegram, "send", lambda self, text: sent.append(text) or 1)
    main(["run", "--profile", str(EXAMPLE), "--out", str(tmp_path), "--no-llm", "--telegram"])
    assert "telegram: sent 1 message(s)" in capsys.readouterr().out
    assert sent and "Nothing new today." in sent[0]  # network is blocked in tests: every source is empty

    def down(self, text):
        raise TelegramError("HTTP 401: Unauthorized")
    monkeypatch.setattr(Telegram, "send", down)
    with pytest.raises(SystemExit, match="digest written, but not delivered to Telegram: HTTP 401"):
        main(["run", "--profile", str(EXAMPLE), "--out", str(tmp_path), "--no-llm", "--telegram"])


def test_cli_dry_run_prints_on_a_cp1252_console(tmp_path, monkeypatch):
    import io
    import sys

    (tmp_path / "digest.json").write_text(json.dumps(digest()), encoding="utf-8")
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))  # a plain Windows console
    main(["notify", str(tmp_path / "digest.json"), "--dry-run"])
    sys.stdout.flush()
    assert "≥70: 2" in raw.getvalue().decode("utf-8")  # found by the first live dry run, which crashed here
