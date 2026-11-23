from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import Config, load_config
from .llm.registry import create_llm
from .plugins import get_plugin
from .redact import default_redactor
from .store.db import Store
from .store.stats import compute_stats

app = typer.Typer(help="sherlog: diagnose failed CI runs and open fix PRs.", no_args_is_help=True)
console = Console()


def build_deps(cfg: Config, repo: str = ""):
    from .pipeline import Deps
    from .sandbox.docker import create_sandbox
    from .workspace import checkout

    token = os.environ.get(cfg.provider.token_env, "")
    prov_cls = get_plugin("sherlog.providers", cfg.provider.name)
    provider = prov_cls(token=token, api_url=cfg.provider.api_url, default_repo=repo)
    redactor = default_redactor(cfg.extra_redact_patterns)
    notifiers = []
    for n in cfg.notifiers:
        url = os.environ.get(n.webhook_env, "")
        if not url:
            console.print(f"[yellow]notifier {n.name}: ${n.webhook_env} not set, skipping[/]")
            continue
        notifiers.append(get_plugin("sherlog.notifiers", n.name)(url, redactor=redactor))
    local = Path.cwd()
    return Deps(
        cfg=cfg, provider=provider, llm=create_llm(cfg.llm), store=Store(os.path.expanduser(cfg.db_path)),
        redactor=redactor, notifiers=notifiers,
        checkout=lambda url, sha: checkout(url, sha, token, local),
        sandbox_factory=lambda d: create_sandbox(str(d), cfg.sandbox))


@app.command()
def investigate(
    run: str = typer.Option(..., "--run", help="Run URL or numeric id"),
    repo: str = typer.Option("", "--repo", help="owner/name (for bare run ids; defaults to $GITHUB_REPOSITORY)"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Diagnose only; no PR, comment, or DB write"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Investigate a failed CI run."""
    from .pipeline import investigate as go
    cfg = load_config(config)
    res = go(build_deps(cfg, repo), run, dry_run=dry_run)
    if as_json:
        typer.echo(json.dumps({"outcome": res.outcome.value, "url": res.url, "seconds": round(res.seconds, 1),
                               "diagnosis": res.diagnosis.model_dump(mode="json"), "notes": res.notes}, indent=2))
        return
    d = res.diagnosis
    console.print(f"[bold]{d.failure_type.value}[/]  confidence {d.confidence:.0%}  risk {d.risk.value}")
    if d.summary:
        console.print(f"[bold]In plain words:[/] {d.summary}")
    console.print(f"[bold]Root cause:[/] {d.root_cause}")
    for n in res.notes:
        console.print(f"[dim]- {n}[/]")
    console.print(f"[bold]Outcome:[/] {res.outcome.value} {res.url}")
    if res.id:
        console.print(f'[dim]Investigation #{res.id}. Follow-up: sherlog ask {res.id} "why did you rule out ...?"[/]')


@app.command()
def stats(
    repo: Optional[str] = typer.Option(None, "--repo"),
    since: Optional[str] = typer.Option(None, "--since", help="ISO date, e.g. 2026-11-01"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Show investigation metrics."""
    cfg = load_config(config)
    s = compute_stats(Store(os.path.expanduser(cfg.db_path)), repo, since)
    if as_json:
        typer.echo(json.dumps(s, indent=2))
        return
    console.print(f"Investigations: [bold]{s['total']}[/]  PRs opened: [bold]{s['fixed']}[/] "
                  f"({s['fix_rate']:.0%})  median time to diagnose: [bold]{s['median_seconds']}s[/]")
    if s["by_type"]:
        t = Table("failure type", "count", "fixed", "median s")
        for k, v in s["by_type"].items():
            t.add_row(k, str(v["count"]), str(v["fixed"]), str(v["median_seconds"]))
        console.print(t)


def _provider(cfg: Config, repo: str = ""):
    token = os.environ.get(cfg.provider.token_env, "")
    return get_plugin("sherlog.providers", cfg.provider.name)(token=token, api_url=cfg.provider.api_url, default_repo=repo)


@app.command()
def sync(config: Optional[Path] = typer.Option(None, "--config", "-c"), as_json: bool = typer.Option(False, "--json")):
    """Refresh merged/closed status of the PRs sherlog opened (needed for `calibrate` and the dashboard)."""
    from .sync import sync_pr_states
    cfg = load_config(config)
    r = sync_pr_states(Store(os.path.expanduser(cfg.db_path)), _provider(cfg))
    if as_json:
        typer.echo(json.dumps(r, indent=2))
        return
    console.print(f"Checked {r['checked']} open PRs: {r['states'] or 'nothing to do'}")
    for e in r["errors"]:
        console.print(f"[yellow]- {e}[/]")


@app.command()
def calibrate(
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    target: Optional[float] = typer.Option(None, help="Wanted merge rate of opened PRs (default from config)"),
    min_samples: Optional[int] = typer.Option(None, help="Resolved PRs needed before recommending"),
    do_sync: bool = typer.Option(False, "--sync", help="Run `sync` first"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Compare stated confidence with whether PRs were merged, and say whether the threshold is right."""
    from .calibration import calibrate as calc
    from .sync import sync_pr_states
    cfg = load_config(config)
    store = Store(os.path.expanduser(cfg.db_path))
    if do_sync:
        sync_pr_states(store, _provider(cfg))
    c = calc(store.all(), cfg.fix.min_confidence, target or cfg.calibration.target_precision,
             min_samples or cfg.calibration.min_samples)
    if as_json:
        typer.echo(json.dumps(c, indent=2))
        return
    r = c["recommendation"]
    console.print(f"[bold]Resolved PRs:[/] {c['resolved']} ({c['open']} still open)   "
                  f"[bold]threshold:[/] {c['current_threshold']}   [bold]target merge rate:[/] {c['target_precision']:.0%}")
    if c["buckets"]:
        t = Table("confidence", "PRs", "merged", "merge rate", "95% CI", "mean stated")
        for b in c["buckets"]:
            t.add_row(f"{b['lo']:.2f}-{b['hi']:.2f}", str(b["n"]), str(b["merged"]), f"{b['rate']:.0%}",
                      f"{b['ci_low']:.0%}-{b['ci_high']:.0%}", f"{b['mean_confidence']:.2f}")
        console.print(t)
        console.print(f"Expected calibration error: {c['expected_calibration_error']}")
    console.print(f"[bold]Recommendation ({r['action']}):[/] threshold {r['threshold']}. {r['reason']}")
    console.print("[dim]Merged is a proxy for correct. PRs only exist above the current threshold, so this can say "
                  "'raise it', never prove that lowering it is safe.[/]")


@app.command()
def history(n: int = typer.Option(20, "-n"), config: Optional[Path] = typer.Option(None, "--config", "-c")):
    """List recent investigations with their ids (use the id with `sherlog ask`)."""
    cfg = load_config(config)
    rows = Store(os.path.expanduser(cfg.db_path)).all()[-n:]
    t = Table("id", "when", "repo", "type", "conf", "outcome", "root cause")
    for r in reversed(rows):
        t.add_row(str(r["id"]), r["created_at"][:16], r["repo"], r["failure_type"], f"{(r['confidence'] or 0):.0%}",
                  r["outcome"], (r["root_cause"] or "")[:60])
    console.print(t)


@app.command()
def ask(
    investigation_id: int = typer.Argument(..., help="Id from `sherlog history` or `sherlog investigate`"),
    question: str = typer.Argument(..., help='e.g. "Why did you rule out the dependency?"'),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
):
    """Ask a follow-up question about a past investigation, answered from its stored transcript."""
    from .chat import ChatUnavailable, answer
    cfg = load_config(config)
    store = Store(os.path.expanduser(cfg.db_path))
    row = store.get(investigation_id)
    if row is None:
        console.print(f"[red]No investigation #{investigation_id}[/]")
        raise typer.Exit(1)
    try:
        a = answer(create_llm(cfg.llm), row, question, [], cfg.chat, default_redactor(cfg.extra_redact_patterns))
    except ChatUnavailable as e:
        console.print(f"[yellow]{e}[/]")
        raise typer.Exit(1)
    console.print(a.text)


@app.command()
def dashboard(
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    db: Optional[Path] = typer.Option(None, "--db", help="Database file (default from config)"),
    host: str = typer.Option("127.0.0.1", help="Keep this on localhost unless you add your own auth"),
    port: int = typer.Option(8765),
):
    """Serve a local, read-only dashboard of investigations and confidence calibration."""
    from .dashboard.server import serve
    cfg = load_config(config)
    srv = serve(cfg, os.path.expanduser(str(db or cfg.db_path)), host, port)
    console.print(f"sherlog dashboard on [bold]http://{host}:{port}[/]  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()


@app.command()
def version():
    typer.echo(__version__)


if __name__ == "__main__":
    app()
