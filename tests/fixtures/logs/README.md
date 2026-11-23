Log fixtures. These are sanitized samples shaped like real GitHub Actions output
(timestamps, `##[group]`, `##[error]` markers). Replace/extend them with genuine logs using
`scripts/collect_fixture.py <run-url>`, which downloads a job log and redacts it.
`MANIFEST.yaml` maps each file to its expected heuristic triage class.
`leaky_secrets.log` contains *fake* credentials used to test redaction.
