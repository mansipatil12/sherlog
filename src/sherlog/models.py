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


class Context(BaseModel):
    run: RunInfo
    log: str
    diff: str = ""
    workflow_yaml: str = ""
    history: list[RunInfo] = Field(default_factory=list)
    history_signatures: dict[str, str] = Field(default_factory=dict)
    flaky_score: float = 0.0  # 0..1, share of recent runs that flip pass/fail
    default_branch: str = "main"


class Triage(BaseModel):
    failure_type: FailureType
    confidence: float
    reason: str = ""


class Evidence(BaseModel):
    source: str
    excerpt: str


class Edit(BaseModel):
    path: str
    old: str
    new: str


class FixProposal(BaseModel):
    summary: str = ""
    verify_command: str = ""  # shell command that fails before the patch and passes after
    edits: list[Edit] = Field(default_factory=list)


class Hypothesis(BaseModel):
    statement: str
    test_plan: str
    status: str = "open"
    evidence: str = ""


class Diagnosis(BaseModel):
    failure_type: FailureType
    root_cause: str
    confidence: float = Field(ge=0, le=1)
    evidence: list[Evidence] = Field(default_factory=list)
    rejected_hypotheses: list[str] = Field(default_factory=list)
    risk: RiskLevel = RiskLevel.MEDIUM
    fix_proposal: FixProposal | None = None
    forced: bool = False  # True if the agent hit a budget without submitting


class Outcome(str, Enum):
    PR = "pr"
    COMMENT = "comment"
    NONE = "none"
