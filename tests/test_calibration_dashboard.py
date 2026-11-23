import json
import threading

import httpx
import pytest
from typer.testing import CliRunner

from sherlog.calibration import calibrate
from sherlog.cli import app
from sherlog.config import Config
from sherlog.dashboard.server import serve
from sherlog.store.db import Record, Store
from sherlog.sync import sync_pr_states

from fakes.fakes import FakeProvider
from test_providers_notifiers import gh


def add(store, conf, state, **kw):
    n = len(store.all()) + 1
    return store.add(Record(provider="p", repo="a/b", run_id=str(n), failure_type="code_bug",
                            outcome="pr", fixed=True, confidence=conf, pr_url=f"https://github.com/a/b/pull/{n}",
                            pr_state=state, root_cause="rc", **kw))


def fill(store, spec):
    """spec: list of (confidence, merged_count, closed_count)"""
    for conf, m, c in spec:
        for _ in range(m):
            add(store, conf, "merged")
        for _ in range(c):
            add(store, conf, "closed")


def calc(store, **kw):
    return calibrate(store.all(), kw.pop("threshold", 0.8), **kw)


# ---- provider / sync ----

def test_github_pr_state():
    p, _ = gh({("GET", "/repos/a/b/pulls/1"): {"state": "closed", "merged": True},
               ("GET", "/repos/a/b/pulls/2"): {"state": "closed", "merged": False},
               ("GET", "/repos/a/b/pulls/3"): {"state": "open", "merged": False}})
    u = "https://github.com/a/b/pull/"
    assert [p.get_pr_state("a/b", u + n) for n in "123"] == ["merged", "closed", "open"]
    with pytest.raises(Exception):
        p.get_pr_state("a/b", "https://github.com/a/b/issues/3")


def test_sync_updates_only_unresolved_and_survives_errors():
    s = Store(":memory:")
    a = add(s, 0.9, "")
    b = add(s, 0.9, "open")
    c = add(s, 0.9, "merged")           # already resolved: must not be re-queried
    d = add(s, 0.85, "")
    prov = FakeProvider("")
    urls = {r["id"]: r["pr_url"] for r in s.all()}
    prov.pr_states = {urls[a]: "merged", urls[b]: "closed", urls[d]: RuntimeError("404")}
    out = sync_pr_states(s, prov)
    st = {r["id"]: r["pr_state"] for r in s.all()}
    assert st[a] == "merged" and st[b] == "closed" and st[c] == "merged" and st[d] == ""
    assert out["checked"] == 2 and len(out["errors"]) == 1 and s.get(a)["pr_state_at"]


# ---- calibration ----

def test_insufficient_data():
    s = Store(":memory:")
    fill(s, [(0.9, 3, 1)])
    add(s, 0.9, "open")
    r = calc(s)["recommendation"]
    assert r["action"] == "insufficient_data" and "4 of the 10" in r["reason"] and "1 still open" in r["reason"]


def test_keep_when_target_met_and_admits_it_cannot_justify_lowering():
    s = Store(":memory:")
    fill(s, [(0.85, 9, 1), (0.95, 5, 0)])
    c = calc(s)
    assert c["recommendation"]["action"] == "keep" and c["overall"]["rate"] == 0.933
    assert "cannot show whether a lower threshold" in c["recommendation"]["reason"]


def test_raise_threshold_when_low_buckets_are_bad_but_high_ones_are_good():
    s = Store(":memory:")
    fill(s, [(0.82, 3, 7), (0.92, 9, 1)])         # 0.8-0.85 merge 30%, 0.9+ merge 90%
    r = calc(s)["recommendation"]
    # smallest threshold that excludes the bad 0.82 band and reaches the target
    assert r["action"] == "raise" and r["threshold"] == 0.85 and "90%" in r["reason"] and "9 of 10" in r["reason"]


def test_no_threshold_reaches_target():
    s = Store(":memory:")
    fill(s, [(0.82, 4, 4), (0.92, 5, 5)])
    r = calc(s)["recommendation"]
    assert r["action"] == "no_threshold_reaches_target" and "fix.enabled: false" in r["reason"]


def test_raise_needs_enough_samples_in_the_higher_band():
    s = Store(":memory:")
    fill(s, [(0.82, 3, 7), (0.97, 2, 0)])          # 0.95+ is 100% but only 2 PRs: not enough to trust
    assert calc(s)["recommendation"]["action"] == "no_threshold_reaches_target"


def test_buckets_ece_open_prs_and_comments_ignored():
    s = Store(":memory:")
    fill(s, [(0.8, 1, 1), (1.0, 2, 0)])
    add(s, 0.9, "open")
    s.add(Record(provider="p", repo="a/b", run_id="x", failure_type="code_bug", outcome="comment", confidence=0.99))
    c = calc(s, min_samples=1)
    assert c["resolved"] == 4 and c["open"] == 1
    b = {x["lo"]: x for x in c["buckets"]}
    assert b[0.8]["n"] == 2 and b[0.8]["rate"] == 0.5 and b[0.95]["n"] == 2 and b[0.95]["rate"] == 1.0   # 1.0 lands in top bucket
    assert c["expected_calibration_error"] == round(2 / 4 * abs(0.8 - 0.5) + 2 / 4 * abs(1.0 - 1.0), 3)
    assert calibrate([], 0.8)["recommendation"]["action"] == "insufficient_data"


# ---- CLI ----

def _cfg(tmp_path, db):
    p = tmp_path / "c.yaml"
    p.write_text(f"db_path: {db}\n")
    return str(p)


def test_calibrate_cli(tmp_path):
    db = tmp_path / "s.db"
    s = Store(str(db))
    fill(s, [(0.85, 9, 1)])
    cfg = _cfg(tmp_path, db)
    j = json.loads(CliRunner().invoke(app, ["calibrate", "-c", cfg, "--json"]).output)
    assert j["recommendation"]["action"] == "keep"
    out = CliRunner().invoke(app, ["calibrate", "-c", cfg, "--target", "0.99"]).output
    assert "raise" in out or "no_threshold" in out
    assert "proxy" in out


# ---- dashboard ----

@pytest.fixture
def server(tmp_path):
    db = tmp_path / "d.db"
    s = Store(str(db))
    fill(s, [(0.85, 9, 1)])
    s.add(Record(provider="p", repo="a/b", run_id="evil", failure_type="test_failure", outcome="comment", confidence=0.4,
                 root_cause="<img src=x onerror=alert(1)>", fix_json=json.dumps({"summary": "s", "edits": []})))
    srv = serve(Config(), str(db), "127.0.0.1", 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_dashboard_serves_page_and_assets_with_strict_csp(server):
    for path, ctype in [("/", "text/html"), ("/app.js", "text/javascript"), ("/style.css", "text/css")]:
        r = httpx.get(server + path)
        assert r.status_code == 200 and r.headers["content-type"].startswith(ctype)
        assert "script-src 'self'" in r.headers["content-security-policy"] and "unsafe-inline" not in r.headers["content-security-policy"]
    assert "<script>" not in httpx.get(server + "/").text            # no inline script (CSP would block it)
    assert "innerHTML" not in httpx.get(server + "/app.js").text.replace("Never innerHTML", "")


def test_dashboard_api(server):
    s = httpx.get(server + "/api/summary").json()
    assert s["stats"]["total"] == 11 and s["calibration"]["recommendation"]["action"] == "keep"
    rows = httpx.get(server + "/api/investigations").json()
    assert len(rows) == 11 and rows[0]["run_id"] == "evil" and "fix_json" not in rows[0]      # newest first, light columns
    d = httpx.get(server + f"/api/investigations/{rows[0]['id']}").json()
    assert d["root_cause"] == "<img src=x onerror=alert(1)>" and d["fix"]["summary"] == "s"   # data returned verbatim; UI uses textContent
    assert httpx.get(server + "/api/investigations/9999").status_code == 404
    assert httpx.get(server + "/nope").status_code == 404
    assert httpx.post(server + "/api/summary").status_code in (404, 501)                      # read-only


def test_seed_script_refuses_real_db_name():
    import subprocess, sys
    r = subprocess.run([sys.executable, "scripts/seed_demo.py", "/tmp/x/sherlog.db"], capture_output=True, text=True)
    assert r.returncode != 0 and "refusing" in (r.stderr + r.stdout)
