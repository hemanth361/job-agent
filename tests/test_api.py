"""Dashboard API: SQLite always, Postgres too when JOBAGENT_TEST_PG_URL is set (CI does)."""
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient
from test_store import db_url, job  # noqa: F401  (db_url is a fixture)

from jobagent import api
from jobagent.__main__ import main
from jobagent.store import STATUSES, Store, events_t

T0 = datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc)
TOKEN = "test-token-not-a-secret"


def seed(url: str) -> dict[str, str]:
    """Five jobs with a known past: two applied (one answered), one interviewing via applied, one legacy."""
    s = Store(url)
    jobs = {
        "acme": job(company="Acme", title="Senior SDET", url="https://boards.example.com/acme/1"),
        "beta": job(company="Beta 100% Labs", title="QA Automation Lead", url="https://boards.example.com/b/2",
                    remote=False),
        "gamma": job(company="gamma", title="SDET II", url="https://boards.example.com/g/3"),
        "delta": job(company="Delta", title="Test Engineer", url="https://boards.example.com/d/4"),
        "old": job(company="Oldco", title="QA Analyst", url="https://boards.example.com/o/5"),
    }
    scores = {"acme": 88, "beta": 72, "gamma": 91, "delta": None, "old": 60}
    for name, j in jobs.items():
        j.score = scores[name]
    s.add(jobs["acme"], "tailored", "by deterministic", at=T0)
    s.add(jobs["beta"], "scored", at=T0)
    s.add(jobs["gamma"], "tailored", at=T0)
    s.add(jobs["delta"], "scored", at=T0 + timedelta(days=1))
    s.add(jobs["old"], "linkedin-handoff", at=T0)  # a pre-lifecycle CSV status
    s.save()
    s.set_status(jobs["acme"].key, "applied")
    s.set_status(jobs["gamma"].key, "applied")
    s.set_status(jobs["gamma"].key, "interviewing")
    s.record_run(T0, fetched=2100, relevant=110, tailored=13, sources=["remotive", "greenhouse"])
    s.save()
    s.close()
    return {name: j.key for name, j in jobs.items()}


@pytest.fixture
def keys(db_url):  # noqa: F811
    return seed(db_url)


@pytest.fixture
def client(db_url, keys):  # noqa: F811
    with TestClient(api.create_app(db_url)) as c:
        yield c


# ---- listing ---------------------------------------------------------------------------

def test_jobs_sorted_by_score_with_unscored_last(client):
    page = client.get("/api/jobs").json()
    assert page["total"] == 5
    assert [j["company"] for j in page["items"]] == ["gamma", "Acme", "Beta 100% Labs", "Oldco", "Delta"]
    asc = client.get("/api/jobs", params={"order": "asc"}).json()["items"]
    assert [j["score"] for j in asc] == [60, 72, 88, 91, None]


def test_filters_combine(client):
    def companies(**params):
        return [j["company"] for j in client.get("/api/jobs", params=params).json()["items"]]
    assert companies(status=["applied", "interviewing"]) == ["gamma", "Acme"]
    assert companies(q="SDET") == ["gamma", "Acme"]  # title, case-insensitive
    assert companies(q="GAMMA") == ["gamma"]  # company, case-insensitive
    assert companies(q="100%") == ["Beta 100% Labs"]  # % is literal, not a wildcard
    assert companies(q="1%0") == []
    assert companies(min_score=80) == ["gamma", "Acme"]
    assert companies(remote="false") == ["Beta 100% Labs"]
    assert companies(remote="true", min_score=80, status="applied") == ["Acme"]
    assert companies(sort="company", order="asc") == ["Acme", "Beta 100% Labs", "Delta", "gamma", "Oldco"]


def test_pagination_reports_the_full_total(client):
    first = client.get("/api/jobs", params={"limit": 2}).json()
    second = client.get("/api/jobs", params={"limit": 2, "offset": 2}).json()
    assert first["total"] == second["total"] == 5
    seen = [j["key"] for j in first["items"] + second["items"]]
    assert len(set(seen)) == 4


@pytest.mark.parametrize("params", [{"sort": "salary"}, {"order": "up"}, {"limit": 0}, {"limit": 201},
                                    {"offset": -1}, {"min_score": 101}, {"q": "x" * 201}])
def test_bad_query_parameters_are_422(client, params):
    assert client.get("/api/jobs", params=params).status_code == 422


# ---- one job ---------------------------------------------------------------------------

def test_job_detail_has_history_and_next_moves(client, keys):
    body = client.get(f"/api/jobs/{keys['gamma'][:8]}").json()
    assert body["key"] == keys["gamma"]
    assert [e["status"] for e in body["history"]] == ["tailored", "applied", "interviewing"]
    assert body["next"] == ["offer", "rejected", "withdrawn"]
    assert body["updated_at"].endswith(("Z", "+00:00"))


def test_a_legacy_status_may_move_to_any_known_one(client, keys):
    body = client.get(f"/api/jobs/{keys['old']}").json()
    assert body["next"] == sorted(STATUSES)


@pytest.mark.parametrize("ref, code", [("ffffffffff", 404), ("abc", 400)])
def test_unknown_or_short_key(client, ref, code):
    assert client.get(f"/api/jobs/{ref}").status_code == code
    assert client.post(f"/api/jobs/{ref}/status", json={"status": "applied"}).status_code == code


# ---- status changes --------------------------------------------------------------------

def test_status_change_follows_the_lifecycle_and_persists(client, keys, db_url):  # noqa: F811
    r = client.post(f"/api/jobs/{keys['acme']}/status", json={"status": "interviewing", "note": "recruiter call"})
    assert r.status_code == 200
    assert r.json()["status"] == "interviewing"
    assert r.json()["history"][-1] == {**r.json()["history"][-1], "status": "interviewing", "note": "recruiter call"}
    s = Store(db_url)  # committed, not just visible in the request's own transaction
    assert s.resolve(keys["acme"])["status"] == "interviewing"
    s.close()


def test_illegal_jump_is_409_and_changes_nothing(client, keys):
    r = client.post(f"/api/jobs/{keys['beta']}/status", json={"status": "offer"})
    assert r.status_code == 409
    assert "force: true" in r.json()["detail"] and "--force" not in r.json()["detail"]
    after = client.get(f"/api/jobs/{keys['beta']}").json()
    assert after["status"] == "scored" and len(after["history"]) == 1
    forced = client.post(f"/api/jobs/{keys['beta']}/status", json={"status": "offer", "force": True}).json()
    assert forced["status"] == "offer" and forced["history"][-1]["note"] == "forced from scored"


def test_same_or_unknown_status(client, keys):
    assert client.post(f"/api/jobs/{keys['acme']}/status", json={"status": "applied"}).status_code == 409
    assert client.post(f"/api/jobs/{keys['acme']}/status", json={"status": "hired"}).status_code == 422
    assert client.post(f"/api/jobs/{keys['acme']}/status", json={}).status_code == 422


# ---- summary, activity, runs -----------------------------------------------------------

def test_summary_funnel_and_response_rate(client, keys):
    s = client.get("/api/summary").json()
    assert s["total"] == 5
    assert s["by_status"] == {"scored": 2, "applied": 1, "interviewing": 1, "linkedin-handoff": 1}
    assert s["funnel"] == [{"stage": "tracked", "jobs": 5}, {"stage": "tailored", "jobs": 2},
                           {"stage": "applied", "jobs": 2}, {"stage": "interviewing", "jobs": 1},
                           {"stage": "offer", "jobs": 0}]
    assert s["response_rate"] == 0.5  # gamma answered, acme hasn't
    # a rejection is an answer too, and a job keeps the stages it reached
    client.post(f"/api/jobs/{keys['acme']}/status", json={"status": "rejected"})
    s = client.get("/api/summary").json()
    assert s["response_rate"] == 1.0 and s["funnel"][2]["jobs"] == 2
    # applying without tailoring still counts as having passed the tailored stage
    client.post(f"/api/jobs/{keys['delta']}/status", json={"status": "applied"})
    s = client.get("/api/summary").json()
    funnel = {f["stage"]: f["jobs"] for f in s["funnel"]}
    assert (funnel["tailored"], funnel["applied"], s["response_rate"]) == (3, 3, round(2 / 3, 3))
    # a withdrawal means it was applied for, but it isn't an answer
    client.post(f"/api/jobs/{keys['delta']}/status", json={"status": "withdrawn"})
    s = client.get("/api/summary").json()
    assert (s["funnel"][2]["jobs"], s["response_rate"]) == (3, round(2 / 3, 3))
    assert s["last_run"]["sources"] == ["greenhouse", "remotive"]
    assert s["last_ok_run"].startswith("2026-12-08T06:00")


def test_imported_rejections_and_withdrawals_count_as_applied(db_url, tmp_path):  # noqa: F811
    """tracker.csv keeps only the latest status, so a rejection or withdrawal is the only trace of applying."""
    csv = tmp_path / "tracker.csv"
    csv.write_text("date,key,company,role,url,source,score,remote,status,notes\n"
                   "2026-12-09,aaaaaaaaaaaa,Acme,SDET,https://x.example/1,test,80,yes,rejected,\n"
                   "2026-12-09,bbbbbbbbbbbb,Beta,SDET,https://x.example/2,test,75,yes,applied,\n"
                   "2026-12-09,cccccccccccc,Gamma,SDET,https://x.example/3,test,65,no,scored,\n"
                   "2026-12-09,dddddddddddd,Delta,SDET,https://x.example/4,test,70,no,withdrawn,\n", encoding="utf-8")
    s = Store(db_url)
    s.import_csv(csv)
    s.close()
    with TestClient(api.create_app(db_url)) as c:
        summary = c.get("/api/summary").json()
    assert [f["jobs"] for f in summary["funnel"]] == [4, 3, 3, 0, 0]
    assert summary["response_rate"] == round(1 / 3, 3)


def test_summary_of_an_empty_tracker(db_url):  # noqa: F811
    with TestClient(api.create_app(db_url)) as c:
        s = c.get("/api/summary").json()
    assert (s["total"], s["response_rate"], s["last_run"], s["last_ok_run"]) == (0, None, None, None)
    assert all(f["jobs"] == 0 for f in s["funnel"])


def test_activity_buckets_by_local_day(client, keys, db_url, monkeypatch):  # noqa: F811
    s = Store(db_url)  # 19:00 UTC on the 9th is 00:30 on the 10th in India
    s.set_status(keys["acme"], "rejected")
    s.conn.execute(events_t.update().where(events_t.c.status == "rejected")
                   .values(at=datetime(2026, 12, 9, 19, 0, tzinfo=timezone.utc)))
    s.save()
    s.close()
    monkeypatch.setattr(api, "now", lambda: datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc))
    ist = {d["day"]: d for d in client.get("/api/activity", params={"days": 5}).json()}
    assert list(ist) == ["2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"]
    assert ist["2026-12-06"] == {"day": "2026-12-06", "new": 0, "applied": 0, "interviewing": 0, "rejected": 0}
    assert ist["2026-12-08"]["new"] == 4 and ist["2026-12-09"]["new"] == 1
    assert ist["2026-12-10"]["rejected"] == 1
    utc_days = {d["day"]: d for d in client.get("/api/activity", params={"days": 5, "tz": "UTC"}).json()}
    assert utc_days["2026-12-09"]["rejected"] == 1
    assert client.get("/api/activity", params={"tz": "Mars/Olympus"}).status_code == 422
    assert client.get("/api/activity", params={"days": 0}).status_code == 422


def test_runs_newest_first_with_failures(client, db_url):  # noqa: F811
    s = Store(db_url)
    s.record_failure(T0 + timedelta(days=1), "boards unreachable")
    s.close()
    runs = client.get("/api/runs").json()
    assert [r["status"] for r in runs] == ["failed", "ok"]
    assert runs[0]["error"] == "boards unreachable" and runs[0]["sources"] == []
    assert runs[1]["fetched"] == 2100


# ---- who may call it -------------------------------------------------------------------

def test_token_guards_everything_but_health(db_url, keys):  # noqa: F811
    with TestClient(api.create_app(db_url, token=TOKEN)) as c:
        assert c.get("/api/health").status_code == 200
        for path in ("/api/jobs", f"/api/jobs/{keys['acme']}", "/api/summary", "/api/runs", "/api/activity",
                     "/api/statuses"):
            r = c.get(path)
            assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer", path
        assert c.post(f"/api/jobs/{keys['acme']}/status", json={"status": "rejected"}).status_code == 401
        for bad in (TOKEN[:-1], TOKEN + "x", ""):
            assert c.get("/api/jobs", headers={"Authorization": f"Bearer {bad}"}).status_code == 401
        assert c.get("/api/jobs", headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401
        assert c.get("/api/jobs", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
        assert c.get("/api/summary").json() == {"detail": "missing or wrong bearer token"}
    s = Store(db_url)
    assert s.resolve(keys["acme"])["status"] == "applied"  # the rejected write never happened
    s.close()


def test_cors_allows_the_dashboard_origin_only(client):
    def preflight(origin):
        return client.options("/api/jobs", headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                                                    "Access-Control-Request-Headers": "authorization"})
    ok = preflight("http://127.0.0.1:3000")
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == "http://127.0.0.1:3000"
    bad = preflight("https://evil.example")
    assert "access-control-allow-origin" not in bad.headers


@pytest.mark.parametrize("host, token, refused", [("127.0.0.1", None, False), ("::1", None, False),
                                                   ("0.0.0.0", None, True), ("192.168.1.5", None, True),
                                                   ("0.0.0.0", TOKEN, False)])
def test_serve_refuses_a_public_bind_without_a_token(host, token, refused):
    if refused:
        with pytest.raises(SystemExit, match="JOBAGENT_API_TOKEN"):
            api.check_bind(host, token)
    else:
        api.check_bind(host, token)


def test_statuses_lists_the_lifecycle(client):
    life = client.get("/api/statuses").json()
    assert life["tailored"] == ["applied", "blocked", "closed", "skipped"] and life["offer"] == ["withdrawn"]


def test_cli_serve_needs_a_db(monkeypatch):
    monkeypatch.delenv("JOBAGENT_DB_URL", raising=False)
    with pytest.raises(SystemExit, match="--db"):
        main(["serve"])


def test_cli_serve_passes_options_through(monkeypatch, db_url):  # noqa: F811
    called = {}
    monkeypatch.setattr(api, "serve", lambda *a: called.setdefault("args", a))
    main(["serve", "--db", db_url, "--port", "8123", "--origin", "http://127.0.0.1:4000", "--no-web"])
    assert called["args"] == (db_url, "127.0.0.1", 8123, ("http://127.0.0.1:4000",), None)


# ---- the built dashboard, served at / ---------------------------------------------------

@pytest.fixture
def web(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text('<!doctype html><script type="module" src="/assets/app.js"></script>')
    (tmp_path / "assets" / "app.js").write_text("console.log('dashboard')")
    return tmp_path


def test_dashboard_is_served_next_to_the_api_with_a_strict_csp(db_url, keys, web):  # noqa: F811
    with TestClient(api.create_app(db_url, web_dir=web)) as c:
        page = c.get("/")
        assert page.status_code == 200 and "assets/app.js" in page.text
        csp = page.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert page.headers["x-content-type-options"] == "nosniff"
        assert c.get("/assets/app.js").headers["content-type"].startswith("text/javascript")
        jobs = c.get("/api/jobs")  # routes declared before the mount still win
        assert jobs.status_code == 200 and jobs.json()["total"] == 5
        assert "content-security-policy" not in jobs.headers
        assert c.get("/docs").status_code == 200 and "content-security-policy" not in c.get("/docs").headers
        assert c.get("/missing.js").status_code == 404


def test_the_page_is_public_but_its_data_needs_the_token(db_url, keys, web):  # noqa: F811
    with TestClient(api.create_app(db_url, token=TOKEN, web_dir=web)) as c:
        assert c.get("/").status_code == 200  # the page holds no data
        assert c.get("/api/summary").status_code == 401
        assert c.get("/api/summary", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_an_unbuilt_dashboard_fails_loudly(db_url, tmp_path):  # noqa: F811
    with pytest.raises(FileNotFoundError, match="npm run build"):
        api.create_app(db_url, web_dir=tmp_path)


def test_cli_serves_the_built_dashboard_when_there_is_one(monkeypatch, db_url, web, tmp_path):  # noqa: F811
    called = {}
    monkeypatch.setattr(api, "serve", lambda *a: called.setdefault("args", a))
    monkeypatch.setattr(api, "WEB_DIST", web)
    main(["serve", "--db", db_url])
    assert called.pop("args")[-1] == web
    monkeypatch.setattr(api, "WEB_DIST", tmp_path / "not-built")
    main(["serve", "--db", db_url])
    assert called.pop("args")[-1] is None  # API only, as before the dashboard existed
    with pytest.raises(SystemExit, match="npm run build"):
        main(["serve", "--db", db_url, "--web", str(tmp_path / "nope")])
