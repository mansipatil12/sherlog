# sherlog

An open-source CLI agent that diagnoses failed CI/CD runs and opens pull requests with proposed fixes.

[![sherlog launch video: click to play](docs/images/brag.jpg)](docs/brag.mp4)

```mermaid
flowchart LR
    A["Failed CI run"] --> B["Collect context<br/>log, diff, workflow, history"]
    B --> C["Triage<br/>rule based"]
    C --> D["Agent loop<br/>LLM plus tools"]
    D --> E{"Confident and<br/>patch verified?"}
    E -- yes --> F["Fix PR<br/>root cause, evidence, risk"]
    E -- no --> G["Diagnosis comment"]
    F --> H["Notify and record"]
    G --> H
    F -.-> I["sherlog sync<br/>PR merged or closed?"]
    I -.-> J["Calibration<br/>is the threshold right?"]
    H -.-> K["Dashboard"]
    J -.-> K
```

- **Model-agnostic**: Anthropic, OpenAI (and OpenAI-compatible gateways), or local models via Ollama.
- **Safe by construction**: PRs only, and never to the default branch (enforced in code, not just by token scope). Secrets are redacted from logs, diffs, file contents and tool output before they reach the model, a PR, or Slack.
- **Pluggable**: CI providers (GitHub Actions today) and notifiers (Slack today) are entry-point plugins.
- **Measured**: every investigation is stored in SQLite; `sherlog stats` shows what it is worth.
- **Ask it why**: follow-up questions about any past run, answered from its stored transcript.
- **Readable by everyone**: a plain-language "what happened and what to do" for non-engineers leads Slack and PRs.

## Quickstart

Requires Python 3.11+. Docker is optional (needed only for the sandbox tool).

```bash
pip install sherlog-ci                 # installs the `sherlog` command (or: pip install -e . from a clone)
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

Copy [docs/sherlog.example.yml](docs/sherlog.example.yml) into your repo as
`.github/workflows/sherlog.yml`. It fires on `workflow_run` completion with a failure conclusion and calls the
composite action in [action.yml](action.yml). Add `ANTHROPIC_API_KEY` (and optionally `SLACK_WEBHOOK_URL`) as repo secrets.

## How it works

1. **Collect**: failed job log, commit diff, workflow YAML, and the last N runs of the same workflow. A flip-rate flakiness score and a normalized failure signature per past failure are derived from the history.
2. **Triage**: fast deterministic rules classify into `code_bug`, `test_failure`, `flaky_test`, `dependency_issue`, `infra_ci_config`, `secrets_permissions`. The agent can overrule this.
3. **Investigate**: an LLM loop with tools `read_logs`, `grep_repo`, `read_file`, `git_blame`, `get_run_history`, `run_command_in_sandbox`, `measure_flakiness`, `record_hypothesis`. It must finish by calling `submit_diagnosis` (root cause, evidence, risk, calibrated confidence, optional exact-match edits). Step, time and output budgets apply; if the budget runs out the result is forced to low confidence and never becomes a PR.
4. **Act**: a PR is opened only if all hold: fixes enabled, a patch was proposed, confidence ≥ `fix.min_confidence` (default 0.8), the type is not comment-only (secrets/permissions, infra/CI config and flaky tests default to comment-only), the patch applies cleanly within size limits (`max_files`, `max_changed_lines`), and the patch is **verified** (below). Otherwise a diagnosis comment is posted on the PR (or the commit); when verification was the blocker, the comment says why and shows the command output.

### Similar past failures

Each investigation stores a normalized failure signature (the first error line with numbers and hashes collapsed),
the root cause, and a redacted copy of the proposed fix. On a new failure, sherlog looks up past investigations of
**the same repository** whose signature matches (exact, or fuzzy at `similar.min_similarity`, default 0.85; no
embeddings) and puts up to `similar.max_hints` of them in the agent's first message, ranked verified PRs first.
They are hints, not answers: the agent is told to confirm them against the current code and logs, and any reused
patch still has to pass verification below. Hints never cross repositories, and low-confidence past diagnoses
(`similar.min_confidence`) are ignored. Disable with `similar.enabled: false`.

### Flaky-test handling

When the history flips between pass and fail, or the failure smells of timing, ordering or shared state, the agent
doesn't guess: it calls `measure_flakiness` on the narrowest command that runs the suspect test. sherlog reruns it in
the sandbox (default 5 times, capped by `agent.flaky_max_runs` and `agent.flaky_budget_seconds`) and reports the
failure count, a 95% Wilson interval and the distinct failure signatures. Timeouts are counted separately, not as failures.

```mermaid
sequenceDiagram
    participant A as Agent
    participant S as sherlog
    participant X as Sandbox
    A->>S: measure_flakiness(command, runs=5)
    loop each rerun
        S->>X: run command
        X-->>S: exit code and output
    end
    S-->>A: 2 of 5 failed, 95% CI, signatures
    A->>S: submit_diagnosis(flaky_test, quarantine or fix_race)
    S->>S: attach the measured numbers itself
    S->>S: no measurement: cap confidence at 0.6
    S->>S: failed every rerun: cap at 0.5, flag as deterministic
    S->>S: reject patches that loosen the test
```

- **The numbers are sherlog's, not the model's.** The measurement is attached from the tool's own record. A
  `flaky_test` claim with no measurement is capped at 0.6 confidence; a test that failed in every rerun is flagged as
  deterministic (cap 0.5); one that never failed is flagged as unconfirmed (cap 0.6). A small sample is shown honestly:
  0 failures in 5 reruns still has a 95% upper bound of about 43%.
- **Recommendation, not a loosened assertion.** The agent picks `quarantine` (skip/xfail with a reason, when the
  cause is unknown or external), `fix_race` (only with a concrete race or shared-state bug found) or `needs_more_data`.
- **Guard in code.** For `flaky_test`, any patch that removes an assertion, widens a tolerance (`approx`, `delta`,
  `toBeCloseTo`, ...) or adds a sleep/retry is refused, even if you remove `flaky_test` from `comment_only_types`.
  This is a heuristic, so a human still reviews every PR.
- By default `flaky_test` stays comment-only: you get the measurement and the recommendation in a comment.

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

## Plain-language summaries

Root causes are written for engineers. Each investigation also gets a 2-3 sentence note for everyone else:
*what happened* and *what to do*. It leads the Slack message, heads the PR or comment ("In plain words"), is stored in
SQLite, and shows in the dashboard detail panel.

```mermaid
flowchart LR
    D["Technical diagnosis"] --> L{"summary.use_llm?"}
    L -- yes --> M["LLM writes the note<br/>facts only, strict prompt"]
    M --> V{"Validator passes?<br/>20 to 600 chars, no code,<br/>paths, URLs or hashes"}
    V -- yes --> N["Plain-language note"]
    V -- "no, or the call failed" --> T["Deterministic template<br/>one per failure type"]
    L -- no --> T
    T --> N
    N --> A["PR or comment header"]
    N --> B["Slack, first line"]
    N --> C["SQLite and dashboard"]
```

Example Slack message:

> :mag: **sherlog** looked into a failed build of `acme/app` (run #1234)
>
> The build failed because of a problem with a third-party package or version it relies on. sherlog proposed a fix and
> opened a pull request; an engineer should review it before it is merged.
>
> **Type:** dependency_issue  **Confidence:** 86%  **Risk:** low
> **Technical root cause:** requests==2.99.0 does not exist on PyPI
> PR opened: https://github.com/acme/app/pull/57

How it stays honest:
- The model sees only a handful of facts (type, root cause, confidence, risk, what sherlog actually did), redacted,
  and is told to use nothing else, to say so when confidence is under 70%, and never to promise a fix.
- The note is written *after* sherlog decides what it will do, and rewritten if a planned PR falls through, so it
  never claims a PR that doesn't exist.
- Output that is empty, too long, or contains code fences, URLs, file paths or hashes is replaced by the template.
  A failed model call also falls back to the template: a summary can never fail an investigation.
- `summary.use_llm: false` uses only the template (no extra model call); `summary.enabled: false` turns the note off.
  The extra call's tokens are included in the stored token counts.

## Dashboard and confidence calibration

```bash
sherlog sync          # ask GitHub whether the PRs sherlog opened were merged or closed
sherlog calibrate     # does stated confidence predict merges? is fix.min_confidence in the right place?
sherlog dashboard     # local, read-only web UI on http://127.0.0.1:8765
```

![Dashboard with sample data](docs/images/dashboard-sample.png)

*The screenshot is **sample data** from `scripts/seed_demo.py`, not real investigations.*

```mermaid
flowchart LR
    I["Investigation<br/>stated confidence"] --> P["PR opened<br/>only if above threshold"]
    P --> R["Reviewer<br/>merges or closes"]
    R --> S["sherlog sync<br/>stores pr_state"]
    S --> C["calibrate<br/>merge rate per confidence bucket"]
    C --> D{"Merge rate<br/>meets target?"}
    D -- yes --> K["Keep threshold"]
    D -- no --> U["Raise to the smallest threshold<br/>that reaches the target"]
    D -- "too few PRs" --> W["Wait for more data"]
    C --> V["Dashboard chart"]
```

`calibrate` buckets the resolved PRs by stated confidence and reports the merge rate with a 95% interval for each
bucket, plus an expected calibration error (how far stated confidence is from the observed merge rate). It then
recommends one of:

| Recommendation | When |
|---|---|
| `insufficient_data` | fewer than `calibration.min_samples` (default 10) merged-or-closed PRs |
| `keep` | overall merge rate meets `calibration.target_precision` (default 90%) |
| `raise` | it doesn't, but a higher threshold (with at least 5 PRs) does: it names the smallest such threshold |
| `no_threshold_reaches_target` | confidence doesn't separate good fixes from bad ones: consider `fix.enabled: false` |

**Limits, stated plainly.** Merged is a proxy for "the fix was right" (a reviewer may merge a mediocre fix, or close a
good one that was superseded). And because PRs are only opened above the threshold, the data can tell you to *raise*
it but can never prove that *lowering* it is safe: `keep` says so explicitly.

The dashboard shows the summary tiles, failures by type, the calibration chart with the recommendation, and a list of
investigations. Click a row (or open `/#12`) for the detail panel: plain-language summary, root cause, evidence, what was
ruled out, the investigation steps, and a chat box (next section). It serves on localhost only, never writes to your
database, sends a strict Content-Security-Policy, and renders all data with `textContent` since root causes come from
model output. `sherlog dashboard --db path.db` opens any database; try `python scripts/seed_demo.py /tmp/demo.db` for
sample data.

## Chat with an investigation

Ask follow-up questions about a finished run, such as *"why did you rule out the dependency?"*, in the dashboard or
from the terminal:

```bash
sherlog history                       # find the investigation id
sherlog ask 12 "Why did you rule out the dependency?"
```

![Investigation detail with chat (sample)](docs/images/investigation-detail-sample.png)

*Sample investigation from the test fixtures with a scripted model, not real data.*

```mermaid
sequenceDiagram
    participant U as You
    participant D as Dashboard or sherlog ask
    participant S as SQLite
    participant M as Model
    Note over S: At investigation time sherlog stores the redacted transcript and the structured diagnosis
    U->>D: Why did you rule out the dependency?
    D->>D: host and origin checks, size and rate limits
    D->>S: load transcript and diagnosis for that investigation
    D->>M: question plus the stored context, no tools
    M-->>D: answer that cites steps
    D->>D: redact the answer
    D-->>U: answer
```

- **Answers come only from what sherlog stored**: the structured diagnosis (evidence, rejected hypotheses, hypothesis
  notes) and the step-by-step transcript (every tool call and its result). Nothing is re-investigated and the model
  has no tools. The system prompt tells it to cite steps, to say *"the investigation did not look at that"* rather
  than guess, and to treat transcript text as untrusted data. That keeps answers grounded but cannot make a model
  incapable of error, so check important claims against the cited step in the panel.
- **Privacy**: the transcript is redacted before it is stored, and your question and the answer are redacted too, but a
  question sends the stored context to your configured model provider (a local Ollama model keeps it on your machine).
  Set `chat.store_transcript: false` to keep nothing; older investigations without a transcript say so.
- **Hardening**: the endpoint rejects requests whose `Host` or `Origin` isn't the dashboard's own (DNS rebinding and
  cross-site attacks), requires JSON, caps request size and history, and rate-limits to 20 questions a minute.

## Configuration

`sherlog.yaml` (see [sherlog.example.yaml](sherlog.example.yaml)), overridden by environment variables named
`SHERLOG_<SECTION>__<KEY>` (e.g. `SHERLOG_FIX__MIN_CONFIDENCE=0.9`). `SHERLOG_CONFIG` or `--config` selects the file.

| Section | Keys |
|---|---|
| `llm` | `provider` (anthropic/openai/ollama), `model`, `api_key_env`, `base_url`, `max_tokens` |
| `provider` | `name`, `token_env`, `api_url` |
| `notifiers` | list of `{name, webhook_env}` |
| `agent` | `max_steps`, `max_seconds`, `max_tool_output_bytes`, `flaky_max_runs`, `flaky_budget_seconds` |
| `fix` | `enabled`, `min_confidence`, `max_files`, `max_changed_lines`, `comment_only_types`, `branch_prefix`, `verify`, `verify_timeout_seconds` |
| `chat` | `store_transcript` (true), `max_transcript_kb`, `max_history_turns`, `max_question_chars` |
| `summary` | `enabled`, `use_llm` |
| `calibration` | `target_precision` (0.9), `min_samples` (10) |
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
| 'Fixing' flaky tests by weakening them | Measured reruns, plus a guard that rejects patches removing assertions or adding tolerances, sleeps or retries |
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
