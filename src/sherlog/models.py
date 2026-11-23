"""Core data models shared across sherlog."""
from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class FailureType(str, Enum):
    CODE_BUG = "code_bug"
    TEST_FAILURE = "test_failure"
    FLAKY_TEST = "flaky_test"
    DEPENDENCY_ISSUE = "dependency_issue"
    INFRA_CI_CONFIG = "infra_ci_config"
    SECRETS_PERMISSIONS = "secrets_permissions"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class RunRef(BaseModel):
    provider: str = "github_actions"
    repo: str  # "owner/name"
    run_id: str


class RunInfo(BaseModel):
    ref: RunRef
    name: str = ""
    job: str = ""
    branch: str = ""
    sha: str = ""
    conclusion: str = ""
    url: str = ""
    created_at: datetime | None = None
    pr_number: int | None = None


class Edit(BaseModel):
    path: str
    old: str
    new: str


class SimilarFailure(BaseModel):
    """A past investigation of the same repo whose failure signature resembles the current one."""
    run_id: str
    similarity: float
    failure_type: str
    root_cause: str
    confidence: float = 0.0
    outcome: str = ""
    verification: str = ""
    pr_url: str = ""
    fix_summary: str = ""
    fix_edits: list[Edit] = Field(default_factory=list)


class Context(BaseModel):
    run: RunInfo
    log: str
    diff: str = ""
    workflow_yaml: str = ""
    history: list[RunInfo] = Field(default_factory=list)
    history_signatures: dict[str, str] = Field(default_factory=dict)
    flaky_score: float = 0.0  # 0..1, share of recent runs that flip pass/fail
    default_branch: str = "main"
    signature: str = ""
    similar: list[SimilarFailure] = Field(default_factory=list)


class Triage(BaseModel):
    failure_type: FailureType
    confidence: float
    reason: str = ""


class Evidence(BaseModel):
    source: str
    excerpt: str


class FixProposal(BaseModel):
    summary: str = ""
    verify_command: str = ""  # shell command that fails before the patch and passes after
    edits: list[Edit] = Field(default_factory=list)


class Hypothesis(BaseModel):
    statement: str
    test_plan: str
    status: str = "open"
    evidence: str = ""


class FlakyMeasurement(BaseModel):
    """Measured by sherlog itself (never taken from the model's claims)."""
    command: str
    runs: int  # completed reruns (timeouts excluded)
    failures: int
    timeouts: int = 0
    signatures: dict[str, int] = Field(default_factory=dict)  # failure signature -> count
    ci_low: float = 0.0  # 95% Wilson interval on the failure rate
    ci_high: float = 1.0

    @property
    def rate(self) -> float:
        return self.failures / self.runs if self.runs else 0.0


class Diagnosis(BaseModel):
    failure_type: FailureType
    root_cause: str
    confidence: float = Field(ge=0, le=1)
    evidence: list[Evidence] = Field(default_factory=list)
    rejected_hypotheses: list[str] = Field(default_factory=list)
    risk: RiskLevel = RiskLevel.MEDIUM
    fix_proposal: FixProposal | None = None
    forced: bool = False  # True if the agent hit a budget without submitting
    flaky_recommendation: str = ""  # quarantine | fix_race | needs_more_data (flaky_test only)
    flaky: FlakyMeasurement | None = None  # attached by sherlog from sandbox reruns
    flaky_note: str = ""
    summary: str = ""  # plain-language note for non-experts, written by sherlog after diagnosis


class Outcome(str, Enum):
    PR = "pr"
    COMMENT = "comment"
    NONE = "none"
