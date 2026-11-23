import json

from typer.testing import CliRunner

from sherlog.cli import app
from sherlog.config import SandboxConfig
from sherlog.sandbox.docker import DockerSandbox
from sherlog.store.db import Record, Store


def test_docker_args_are_locked_down(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/docker")
    sb = DockerSandbox("/repo", SandboxConfig())
    a = sb.build_args("pytest", "n", network=True)
    assert "--network=none" in a            # network requested but not allowed by config
    assert "--cap-drop=ALL" in a and "/repo:/src:ro" in a and not any("TOKEN" in x for x in a)
    sb2 = DockerSandbox("/repo", SandboxConfig(allow_network=True))
    assert "--network=bridge" in sb2.build_args("x", "n", True) and "--network=none" in sb2.build_args("x", "n", False)


def test_stats_cli(tmp_path):
    db = tmp_path / "s.db"
    st = Store(str(db))
    st.add(Record(provider="p", repo="a/b", run_id="1", failure_type="code_bug", outcome="pr", fixed=True,
                  seconds_to_diagnose=12.5, confidence=0.9))
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"db_path: {db}\n")
    r = CliRunner().invoke(app, ["stats", "-c", str(cfg), "--json"])
    assert r.exit_code == 0
    s = json.loads(r.output)
    assert s["total"] == 1 and s["fixed"] == 1 and s["median_seconds"] == 12.5
    assert "code_bug" in CliRunner().invoke(app, ["stats", "-c", str(cfg)]).output
