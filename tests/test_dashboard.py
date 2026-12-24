"""The built dashboard in a real browser, against a real `create_app` on a seeded SQLite tracker.

Needs `npm ci && npm run build` in web/ and `pip install -e ".[dev,db,api,e2e]"` + `playwright install chromium`.
Skipped when either is missing, except with JOBAGENT_E2E=1 (CI's dashboard job), where missing means failed.
"""
import os
import re
import socket
import threading
import time

import pytest

REQUIRED = os.environ.get("JOBAGENT_E2E") == "1"
if not REQUIRED:
    for module in ("fastapi", "sqlalchemy", "uvicorn", "pytest_playwright"):
        pytest.importorskip(module)

import uvicorn
from playwright.sync_api import expect
from test_api import T0, TOKEN, seed
from test_store import job

from jobagent import api
from jobagent.store import Store

if not (api.WEB_DIST / "index.html").is_file():
    if REQUIRED:
        raise RuntimeError(f"JOBAGENT_E2E=1 but there is no built dashboard in {api.WEB_DIST}")
    pytest.skip("dashboard not built (npm run build in web/)", allow_module_level=True)


class Site:
    def __init__(self, url: str, db: str, keys: dict[str, str]):
        self.url, self.db, self.keys = url, db, keys

    def status(self, name: str) -> str:
        s = Store(self.db)
        try:
            return s.resolve(self.keys[name])["status"]
        finally:
            s.close()

    def notes(self, name: str) -> list[str]:
        s = Store(self.db)
        try:
            return [e["note"] for e in s.history(self.keys[name])]
        finally:
            s.close()


@pytest.fixture
def start(tmp_path):
    running = []

    def _start(token: str | None = None, extra: list | None = None) -> Site:
        db = f"sqlite:///{(tmp_path / 'jobs.db').as_posix()}"
        keys = seed(db)
        if extra:
            s = Store(db)
            for j in extra:
                s.add(j, "scored", at=T0)
            s.save()
            s.close()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(api.create_app(db, token, web_dir=api.WEB_DIST), log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        running.append((server, thread))
        deadline = time.monotonic() + 15
        while not server.started:
            assert time.monotonic() < deadline, "server did not start"
            time.sleep(0.02)
        return Site(f"http://127.0.0.1:{sock.getsockname()[1]}", db, keys)

    yield _start
    for server, thread in running:
        server.should_exit = True
        thread.join(10)


@pytest.fixture
def tab(page):
    """A page that fails the test on any script error or CSP violation."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("console", lambda m: problems.append(m.text) if "Content Security Policy" in m.text else None)
    yield page
    assert problems == []


def companies(page):
    return page.locator("tbody .company")


def test_overview_and_jobs_match_the_tracker(start, tab):
    tab.goto(start().url)
    expect(companies(tab)).to_have_text(["gamma", "Acme", "Beta 100% Labs", "Oldco", "Delta"])
    expect(tab.get_by_test_id("page-label")).to_have_text("1–5 of 5")
    expect(tab.get_by_test_id("funnel-applied")).to_have_text("2")
    expect(tab.get_by_test_id("funnel-interviewing")).to_have_text("1")
    expect(tab.get_by_test_id("response-rate")).to_have_text("50%")
    expect(tab.locator(".nav")).to_contain_text("13 tailored")


def test_filters_live_in_the_url_and_survive_a_reload(start, tab):
    tab.goto(start().url)
    tab.get_by_role("button", name="Scored", exact=True).click()
    expect(companies(tab)).to_have_text(["Beta 100% Labs", "Delta"])
    tab.get_by_label("Search company or title").fill("100%")
    expect(companies(tab)).to_have_text(["Beta 100% Labs"])
    expect(tab).to_have_url(re.compile(r"\?tab=scored&q=100%25$"))
    tab.reload()
    expect(companies(tab)).to_have_text(["Beta 100% Labs"])
    expect(tab.get_by_role("button", name="Scored", exact=True)).to_have_attribute("aria-pressed", "true")
    tab.get_by_role("button", name="Clear").click()
    expect(companies(tab)).to_have_count(5)
    expect(tab).not_to_have_url(re.compile(r"\?"))


def test_clear_beats_a_search_still_being_typed(start, tab):
    tab.goto(start().url)
    tab.get_by_role("button", name="Scored", exact=True).click()
    expect(companies(tab)).to_have_count(2)
    # Type and clear inside one browser task, so the debounce cannot fire in between on a slow runner.
    tab.evaluate("""() => {
        const box = document.querySelector('input[type=search]');
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(box, 'zzz');
        box.dispatchEvent(new Event('input', { bubbles: true }));
        [...document.querySelectorAll('button')].find((b) => b.textContent === 'Clear').click();
    }""")
    tab.wait_for_timeout(500)  # past the 250 ms debounce
    expect(tab.get_by_label("Search company or title")).to_have_value("")
    expect(companies(tab)).to_have_count(5)


def test_moving_a_job_saves_it_and_refreshes_every_panel(start, tab):
    site = start()
    tab.goto(site.url)
    tab.get_by_role("button", name=re.compile("Acme")).click()
    panel = tab.get_by_role("dialog")
    panel.get_by_label("Note for this move").fill("Priya replied")
    panel.get_by_role("button", name="Interviewing", exact=True).click()
    expect(panel.locator(".history li").first).to_contain_text("Priya replied")
    expect(tab.get_by_test_id("funnel-interviewing")).to_have_text("2")
    expect(tab.get_by_test_id("response-rate")).to_have_text("100%")
    expect(tab.locator(f'tr[data-key="{site.keys["acme"]}"] .status')).to_have_text("Interviewing")
    assert site.status("acme") == "interviewing"
    assert "Priya replied" in site.notes("acme")


def test_an_illegal_move_is_refused_until_forced(start, tab):
    site = start()
    tab.goto(site.url)
    tab.get_by_role("button", name=re.compile("Beta")).click()
    panel = tab.get_by_role("dialog")
    panel.get_by_label("Other status").select_option("offer")
    panel.get_by_role("button", name="Move", exact=True).click()
    expect(panel.get_by_role("alert")).to_contain_text("scored")
    assert site.status("beta") == "scored"
    panel.get_by_role("button", name="Force move to Offer").click()
    expect(panel.locator(".kv .status")).to_have_text("Offer")
    assert site.status("beta") == "offer"


def test_the_panel_owns_the_keyboard(start, tab):
    tab.goto(start().url)
    row = tab.get_by_role("button", name=re.compile("Acme"))
    row.focus()
    tab.keyboard.press("Enter")
    link = tab.get_by_role("link", name="Open posting")
    expect(link).to_have_attribute("href", "https://boards.example.com/acme/1")
    inside = "() => document.querySelector('[role=dialog]').contains(document.activeElement)"
    assert tab.evaluate(inside)
    tab.keyboard.press("Shift+Tab")
    expect(link).to_be_focused()  # wrapped backwards to the last stop
    tab.keyboard.press("Tab")
    expect(tab.get_by_role("button", name="Close", exact=True)).to_be_focused()
    for _ in range(20):
        tab.keyboard.press("Tab")
        assert tab.evaluate(inside)
    tab.keyboard.press("Escape")
    expect(tab.get_by_role("dialog")).to_have_count(0)
    expect(row).to_be_focused()


def test_the_posting_button_keeps_its_height_in_a_short_window(start, tab):
    tab.set_viewport_size({"width": 1280, "height": 500})
    tab.goto(start().url)
    tab.get_by_role("button", name=re.compile("Acme")).click()
    link = tab.get_by_role("link", name="Open posting")
    expect(link).to_be_visible()
    assert link.bounding_box()["height"] == 40  # a full panel once squashed it to 16


def test_hostile_posting_data_is_text_not_markup(start, tab):
    evil = job(company="<img src=x onerror=alert(1)>", title="SDET", url="javascript:alert(1)")
    tab.on("dialog", lambda d: pytest.fail(f"script ran: {d.message}"))
    tab.goto(start(extra=[evil]).url)
    tab.get_by_role("button", name=re.compile("onerror")).click()
    panel = tab.get_by_role("dialog")
    expect(panel).to_contain_text("No usable link")
    expect(panel.get_by_role("link")).to_have_count(0)
    expect(tab.locator("img")).to_have_count(0)


def test_paging(start, tab):
    many = [job(company=f"Co {i:03}", title="SDET", url=f"https://boards.example.com/many/{i}") for i in range(60)]
    tab.goto(start(extra=many).url)
    expect(tab.get_by_test_id("page-label")).to_have_text("1–50 of 65")
    tab.get_by_role("button", name="Next page").click()
    expect(tab.get_by_test_id("page-label")).to_have_text("51–65 of 65")
    expect(companies(tab)).to_have_count(15)
    expect(tab.get_by_role("button", name="Next page")).to_be_disabled()
    tab.get_by_role("button", name="Applied", exact=True).click()  # a new filter starts at page 1
    expect(tab.get_by_test_id("page-label")).to_have_text("1–1 of 1")


def test_token_gate(start, tab):
    tab.goto(start(token=TOKEN).url)
    box = tab.get_by_label("API token")
    expect(tab.locator("table")).to_have_count(0)
    box.fill("wrong")
    tab.get_by_role("button", name="Unlock").click()
    expect(tab.get_by_role("alert")).to_have_text("That token was not accepted.")
    box.fill(TOKEN)
    tab.get_by_role("button", name="Unlock").click()
    expect(companies(tab)).to_have_count(5)
    assert TOKEN not in tab.url
    tab.reload()  # sessionStorage keeps it for this tab
    expect(companies(tab)).to_have_count(5)


def test_runs_view_is_linkable(start, tab):
    site = start()
    tab.goto(site.url + "/?view=runs")
    row = tab.locator("tbody tr")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("2100")
    expect(row).to_contain_text("greenhouse, remotive")


def test_an_unreachable_api_says_so(start, tab):
    site = start()
    tab.route("**/api/**", lambda r: r.abort())
    tab.goto(site.url)
    expect(tab.get_by_role("alert").first).to_contain_text("can't reach the jobagent API")


def test_phone_width_has_no_sideways_scroll(start, tab):
    tab.set_viewport_size({"width": 375, "height": 812})
    tab.goto(start().url)
    expect(companies(tab)).to_have_count(5)
    fits = "() => document.documentElement.scrollWidth <= window.innerWidth"
    assert tab.evaluate(fits)
    tab.get_by_role("button", name=re.compile("Acme")).click()
    expect(tab.get_by_role("link", name="Open posting")).to_be_visible()
    assert tab.evaluate(fits)
