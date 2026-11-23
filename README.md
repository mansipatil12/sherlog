# sherlog

An open-source CLI agent that diagnoses failed CI/CD runs and opens pull requests with proposed fixes.

```
failed run ─► collect context ─► triage ─► agent loop (tools) ─► confident? ─► PR with root cause + evidence + risk
                                                                  └─ no ────► diagnosis comment only
```

- **Model-agnostic**: Anthropic, OpenAI (and OpenAI-compatible gateways), or local models via Ollama.
- **Safe by construction**: PRs only, and never to the default branch (enforced in code, not just by token scope). Secrets are redacted from logs, diffs, file contents and tool output before they reach the model, a PR, or Slack.
- **Pluggable**: CI providers (GitHub Actions today) and notifiers (Slack today) are entry-point plugins.
- **Measured**: every investigation is stored in SQLite; `sherlog stats` shows what it is worth.

## Quickstart

Requires Python 3.11+. Docker is optional (needed only for the sandbox tool).

```bash
pip install -e .                       # from a clone of this repo
export GITHUB_TOKEN=...                # needs: actions:read, contents:write, pull-requests:write
export ANTHROPIC_API_KEY=...           # or OPENAI_API_KEY, or use Ollama (no key)

# Diagnose only: no PR, no comment, nothing stored
sherlog investigate --run https://github.com/OWNER/REPO/actions/runs/123456789 --dry-run

# For real
sherlog investigate --run https://github.com/OWNER/REPO/actions/runs/123456789
sherlog stats
```

Local model: `SHERLOG_LLM__PROVIDER=ollama SHERLOG_LLM__MODEL=llama3.1 sherlog investigate --run ...`
(use a model with tool-calling support).

### Run it automatically on failures

Copy [.github/workflows/sherlog.example.yml](.github/workflows/sherlog.example.yml) into your repo as
`.github/workflows/sherlog.yml`. It fires on `workflow_run` completion with a failure conclusion and calls the
composite action in [action.yml](action.yml). Add `ANTHROPIC_API_KEY` (and optionally `SLACK_WEBHOOK_URL`) as repo secrets.

## How it works

1. **Collect**: failed job log, commit diff, workflow YAML, and the last N runs of the same workflow. A flip-rate flakiness score and a normalized failure signature per past failure are derived from the history.
2. **Triage**: fast deterministic rules classify into `code_bug`, `test_failure`, `flaky_test`, `dependency_issue`, `infra_ci_config`, `secrets_permissions`. The agent can overrule this.
3. **Investigate**: an LLM loop with tools `read_logs`, `grep_repo`, `read_file`, `git_blame`, `get_run_history`, `run_command_in_sandbox`, `record_hypothesis`. It must finish by calling `submit_diagnosis` (root cause, evidence, risk, calibrated confidence, optional exact-match edits). Step, time and output budgets apply; if the budget runs out the result is forced to low confidence and never becomes a PR.
4. **Act**: a PR is opened only if all hold: fixes enabled, a patch was proposed, confidence ≥ `fix.min_confidence` (default 0.8), the type is not comment-only (secrets/permissions, infra/CI config and flaky tests default to comment-only), the patch applies cleanly within size limits (`max_files`, `max_changed_lines`), and the patch is **verified** (below). Otherwise a diagnosis comment is posted on the PR (or the commit); when verification was the blocker, the comment says why and shows the command output.

### Similar past failures

Each investigation stores a normalized failure signature (the first error line with numbers and hashes collapsed),
the root cause, and a redacted copy of the proposed fix. On a new failure, sherlog looks up past investigations of
**the same repository** whose signature matches (exact, or fuzzy at `similar.min_similarity`, default 0.85; no
embeddings) and puts up to `similar.max_hints` of them in the agent's first message, ranked verified PRs first.
They are hints, not answers: the agent is told to confirm them against the current code and logs, and any reused
patch still has to pass verification below. Hints never cross repositories, and low-confidence past diagnoses
(`similar.min_confidence`) are ignored. Disable with `similar.enabled: false`.

### Patch verification

Every proposed fix comes with a `verify_command` (for example `pip install -e .[dev] && pytest tests/test_cart.py`).
Before any branch is created, sherlog runs it in the sandbox:

1. on the **unpatched** checkout. It must **fail**, otherwise it does not reproduce the problem and proves nothing;
2. on a **temporary patched copy** of the repo (your checkout is never modified). It must **pass**.

Only then is the PR opened, with the result in the description. If the command is missing, the sandbox is unavailable
(no Docker), the baseline passes, it times out, or it still fails after the patch, you get a diagnosis comment instead.
So **without Docker, sherlog will not open fix PRs**; set `fix.verify: false` to turn this check off (not recommended).
The sandbox has no network by default, so a command that needs to install dependencies requires `sandbox.allow_network: true`.

5. **Record**: failure type, time to diagnose, confidence, tokens, outcome and fixed/not go to SQLite (`~/.sherlog/sherlog.db`).

## Configuration

`sherlog.yaml` (see [sherlog.example.yaml](sherlog.example.yaml)), overridden by environment variables named
`SHERLOG_<SECTION>__<KEY>` (e.g. `SHERLOG_FIX__MIN_CONFIDENCE=0.9`). `SHERLOG_CONFIG` or `--config` selects the file.

| Section | Keys |
|---|---|
| `llm` | `provider` (anthropic/openai/ollama), `model`, `api_key_env`, `base_url`, `max_tokens` |
| `provider` | `name`, `token_env`, `api_url` |
| `notifiers` | list of `{name, webhook_env}` |
| `agent` | `max_steps`, `max_seconds`, `max_tool_output_bytes` |
| `fix` | `enabled`, `min_confidence`, `max_files`, `max_changed_lines`, `comment_only_types`, `branch_prefix`, `verify`, `verify_timeout_seconds` |
| `similar` | `enabled`, `min_similarity`, `max_hints`, `lookback`, `min_confidence` |
| `sandbox` | `enabled`, `image`, `allow_network`, `timeout_seconds`, `memory`, `cpus` |
| top level | `history_runs`, `db_path`, `extra_redact_patterns` |

## Safety model

| Risk | Mitigation |
|---|---|
| Pushing to the default branch | `fix/guards.py` rejects the default/protected branches and any branch not starting with `sherlog/fix-`; changes go through the API to a new branch, then a PR |
| Secrets sent to the model | `redact.py`: known token formats, `key=value` secrets, URL credentials, private keys, high-entropy strings, values of secret-looking env vars, plus your own `extra_redact_patterns`. Applied to the whole initial context and to every tool result |
| Prompt injection from logs/code | System prompt marks them as untrusted; the agent has no network or write tools; patches are size-limited and need a confidence threshold; a human reviews every PR |
| Sandboxed commands | Docker with no network by default, no secrets, all capabilities dropped, memory/CPU/pids caps, tmpfs copy of the repo mounted read-only |
| Fixes that don't fix anything | Patch verification: fails before, passes after, in the sandbox, or no PR |
| Destructive or huge patches | Exact-match edits (the old text must match exactly once), max files/lines, no `.git` edits |

Redaction is best-effort pattern matching, not a guarantee. Use a model provider you trust with your logs, or a local model.

## Writing plugins

Implement `sherlog.providers.base.CIProvider` or `sherlog.notifiers.base.Notifier` and register an entry point:

```toml
[project.entry-points."sherlog.providers"]
circleci = "my_pkg.circleci:CircleCIProvider"
```

then set `provider.name: circleci`.

## Development

```bash
pip install -e ".[dev]" && pytest
```

Tests use a scripted fake LLM, fake provider and fake sandbox, plus log samples in
[tests/fixtures/logs](tests/fixtures/logs). Add real samples with `scripts/collect_fixture.py`.

## License

Apache 2.0, see [LICENSE](LICENSE).
