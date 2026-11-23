"""Tool schemas exposed to the model."""
from __future__ import annotations

from ..llm.base import ToolSpec

_ft = ["code_bug", "test_failure", "flaky_test", "dependency_issue", "infra_ci_config", "secrets_permissions"]

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(name="read_logs",
             description="Read lines from the failed job log. Use a pattern or line range; do not request the whole log.",
             input_schema={"type": "object", "properties": {
                 "start_line": {"type": "integer", "minimum": 1}, "end_line": {"type": "integer"},
                 "pattern": {"type": "string", "description": "Regex; returns matches with context"},
                 "context_lines": {"type": "integer", "default": 5, "maximum": 50}}}),
    ToolSpec(name="grep_repo", description="Regex search over the repository at the failing commit.",
             input_schema={"type": "object", "required": ["pattern"], "properties": {
                 "pattern": {"type": "string"}, "path_glob": {"type": "string", "description": "e.g. 'src/**/*.py'"},
                 "ignore_case": {"type": "boolean", "default": False},
                 "max_results": {"type": "integer", "default": 50, "maximum": 200}}}),
    ToolSpec(name="read_file", description="Read a file at the failing commit (or another ref).",
             input_schema={"type": "object", "required": ["path"], "properties": {
                 "path": {"type": "string"}, "start_line": {"type": "integer", "minimum": 1},
                 "end_line": {"type": "integer"},
                 "ref": {"type": "string", "description": "Commit/branch; defaults to the failing SHA"}}}),
    ToolSpec(name="git_blame", description="Show which commit/author last changed the given lines.",
             input_schema={"type": "object", "required": ["path"], "properties": {
                 "path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}}),
    ToolSpec(name="get_run_history",
             description="Previous runs of the same workflow with results and failure signatures. Use to judge flakiness or find when it started failing.",
             input_schema={"type": "object", "properties": {
                 "limit": {"type": "integer", "default": 20, "maximum": 50}}}),
    ToolSpec(name="run_command_in_sandbox",
             description="Run a command in an isolated container holding a copy of the repo at the failing commit. No secrets; network off by default; hard timeout. Use to test a hypothesis (rerun one test, check a version, validate a patch).",
             input_schema={"type": "object", "required": ["command"], "properties": {
                 "command": {"type": "string"},
                 "timeout_seconds": {"type": "integer", "default": 60, "maximum": 300},
                 "network": {"type": "boolean", "default": False}}}),
    ToolSpec(name="measure_flakiness",
             description="Rerun a command several times in the sandbox and report the observed failure rate with a 95% interval and the distinct failure signatures. Use it on the NARROWEST command that runs the suspect test (one test, not the whole suite). Required before you call something a flaky test.",
             input_schema={"type": "object", "required": ["command"], "properties": {
                 "command": {"type": "string"},
                 "runs": {"type": "integer", "default": 5, "minimum": 1, "maximum": 20,
                          "description": "Reruns; more gives a tighter estimate but costs time"},
                 "timeout_seconds": {"type": "integer", "default": 120, "maximum": 300},
                 "network": {"type": "boolean", "default": False}}}),
    ToolSpec(name="record_hypothesis",
             description="Record a hypothesis and how you will test it, or update its status after testing.",
             input_schema={"type": "object", "required": ["statement", "test_plan"], "properties": {
                 "statement": {"type": "string"}, "test_plan": {"type": "string"},
                 "status": {"type": "string", "enum": ["open", "confirmed", "rejected"], "default": "open"},
                 "evidence": {"type": "string"}}}),
    ToolSpec(name="submit_diagnosis",
             description="Finish the investigation with the root cause and a calibrated confidence. Include a minimal fix_proposal only if you are confident; edits are exact search-and-replace (old must occur exactly once in the file).",
             input_schema={"type": "object",
                           "required": ["failure_type", "root_cause", "confidence", "evidence", "risk"],
                           "properties": {
                               "failure_type": {"type": "string", "enum": _ft},
                               "root_cause": {"type": "string"},
                               "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                               "evidence": {"type": "array", "minItems": 1, "items": {
                                   "type": "object", "required": ["source", "excerpt"], "properties": {
                                       "source": {"type": "string", "description": "log:<line> | file:<path>:<line> | run:<id>"},
                                       "excerpt": {"type": "string"}}}},
                               "rejected_hypotheses": {"type": "array", "items": {"type": "string"}},
                               "risk": {"type": "string", "enum": ["low", "medium", "high"]},
                               "flaky_recommendation": {"type": "string", "enum": ["quarantine", "fix_race", "needs_more_data"],
                                                        "description": "Only for flaky_test: quarantine the test, fix a concrete race, or gather more data"},
                               "fix_proposal": {"type": "object", "properties": {
                                   "summary": {"type": "string"},
                                   "verify_command": {"type": "string", "description": "Shell command (run from the repo root in the sandbox) that reproduces the CI failure on the unpatched code and succeeds once the patch is applied, e.g. 'pip install -e .[dev] && pytest tests/test_cart.py -x'. It is run before and after the patch; the PR is only opened if it fails before and passes after."},
                                   "edits": {"type": "array", "items": {
                                       "type": "object", "required": ["path", "old", "new"], "properties": {
                                           "path": {"type": "string"}, "old": {"type": "string"},
                                           "new": {"type": "string"}}}}}}}}),
]
