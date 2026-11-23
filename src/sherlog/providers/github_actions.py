"""GitHub Actions provider using the REST API."""
from __future__ import annotations

import base64
import io
import re
import zipfile
from datetime import datetime

import httpx

from ..models import RunInfo, RunRef

_URL = re.compile(r"github\.com/([^/]+/[^/]+)/actions/runs/(\d+)")


class GitHubError(RuntimeError):
    pass


class GitHubActionsProvider:
    name = "github_actions"

    def __init__(self, token: str, api_url: str = "https://api.github.com",
                 client: httpx.Client | None = None, default_repo: str = ""):
        self.token = token
        self.api = api_url.rstrip("/")
        self.default_repo = default_repo
        self.http = client or httpx.Client(timeout=60, follow_redirects=True)

    # -- plumbing --
    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        r = self.http.request(method, f"{self.api}{path}", headers=headers, **kw)
        if r.status_code >= 400:
            raise GitHubError(f"GitHub {method} {path} -> {r.status_code}: {r.text[:300]}")
        return r

    def _get(self, path: str, **kw) -> dict | list:
        return self._req("GET", path, **kw).json()

    # -- parsing --
    def parse_run(self, run: str) -> RunRef:
        m = _URL.search(run)
        if m:
            return RunRef(repo=m.group(1), run_id=m.group(2))
        if run.isdigit():
            import os
            repo = self.default_repo or os.environ.get("GITHUB_REPOSITORY", "")
            if not repo:
                raise GitHubError("Bare run id needs --repo or GITHUB_REPOSITORY")
            return RunRef(repo=repo, run_id=run)
        raise GitHubError(f"Cannot parse run reference: {run!r}")

    @staticmethod
    def _to_info(repo: str, d: dict) -> RunInfo:
        ts = d.get("created_at")
        prs = d.get("pull_requests") or []
        return RunInfo(
            ref=RunRef(repo=repo, run_id=str(d["id"])), name=d.get("name") or "",
            branch=d.get("head_branch") or "", sha=d.get("head_sha") or "",
            conclusion=d.get("conclusion") or d.get("status") or "", url=d.get("html_url") or "",
            created_at=datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None,
            pr_number=prs[0]["number"] if prs else None,
        )

    def get_run(self, ref: RunRef) -> RunInfo:
        d = self._get(f"/repos/{ref.repo}/actions/runs/{ref.run_id}")
        info = self._to_info(ref.repo, d)  # type: ignore[arg-type]
        info.job = self._failed_job(ref).get("name", "")
        return info

    def _failed_job(self, ref: RunRef) -> dict:
        jobs = self._get(f"/repos/{ref.repo}/actions/runs/{ref.run_id}/jobs", params={"per_page": 100})["jobs"]  # type: ignore[index]
        for j in jobs:
            if j.get("conclusion") == "failure":
                return j
        return jobs[0] if jobs else {}

    def get_failed_log(self, ref: RunRef) -> tuple[str, str]:
        job = self._failed_job(ref)
        if not job:
            raise GitHubError("Run has no jobs")
        r = self._req("GET", f"/repos/{ref.repo}/actions/jobs/{job['id']}/logs")
        return job["name"], r.text

    def get_run_log_for_signature(self, ref: RunRef) -> str:
        try:
            return self.get_failed_log(ref)[1]
        except GitHubError:
            return ""

    def get_commit_diff(self, repo: str, sha: str) -> str:
        r = self._req("GET", f"/repos/{repo}/commits/{sha}",
                      headers={"Accept": "application/vnd.github.diff"})
        return r.text

    def get_file(self, repo: str, path: str, ref: str) -> str | None:
        try:
            d = self._get(f"/repos/{repo}/contents/{path}", params={"ref": ref})
        except GitHubError as e:
            if "404" in str(e):
                return None
            raise
        if isinstance(d, dict) and d.get("encoding") == "base64":
            return base64.b64decode(d["content"]).decode("utf-8", "replace")
        return None

    def get_workflow_yaml(self, ref: RunRef, run: RunInfo) -> str:
        d = self._get(f"/repos/{ref.repo}/actions/runs/{ref.run_id}")
        path = d.get("path", "")  # type: ignore[union-attr]
        return (self.get_file(ref.repo, path, run.sha) or "") if path else ""

    def list_runs(self, ref: RunRef, run: RunInfo, limit: int, branch: str | None = None) -> list[RunInfo]:
        d = self._get(f"/repos/{ref.repo}/actions/runs", params={
            "per_page": min(limit + 1, 100), "status": "completed",
            **({"branch": branch} if branch else {})})
        wf = self._get(f"/repos/{ref.repo}/actions/runs/{ref.run_id}").get("workflow_id")  # type: ignore[union-attr]
        out = []
        for r in d["runs"]:  # type: ignore[index]
            if r["id"] == int(ref.run_id) or r.get("workflow_id") != wf:
                continue
            out.append(self._to_info(ref.repo, r))
        return out[:limit]

    def default_branch(self, repo: str) -> str:
        return self._get(f"/repos/{repo}")["default_branch"]  # type: ignore[index]

    def clone_url(self, repo: str) -> str:
        return f"https://github.com/{repo}.git"

    # -- writes --
    def create_branch(self, repo: str, branch: str, from_sha: str) -> None:
        self._req("POST", f"/repos/{repo}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": from_sha})

    def commit_files(self, repo: str, branch: str, files: dict[str, str], message: str) -> str:
        sha = ""
        for path, content in files.items():
            existing = None
            try:
                existing = self._get(f"/repos/{repo}/contents/{path}", params={"ref": branch})
            except GitHubError:
                pass
            body = {"message": message, "branch": branch,
                    "content": base64.b64encode(content.encode()).decode()}
            if isinstance(existing, dict) and existing.get("sha"):
                body["sha"] = existing["sha"]
            sha = self._req("PUT", f"/repos/{repo}/contents/{path}", json=body).json()["commit"]["sha"]
        return sha

    def open_pull_request(self, repo: str, head: str, base: str, title: str, body: str) -> str:
        return self._req("POST", f"/repos/{repo}/pulls",
                         json={"title": title, "head": head, "base": base, "body": body}).json()["html_url"]

    def get_pr_state(self, repo: str, pr_url: str) -> str:
        m = re.search(r"/pull/(\d+)", pr_url)
        if not m:
            raise GitHubError(f"not a pull request url: {pr_url}")
        d = self._get(f"/repos/{repo}/pulls/{m.group(1)}")
        if d.get("merged") or d.get("merged_at"):  # type: ignore[union-attr]
            return "merged"
        return "open" if d.get("state") == "open" else "closed"  # type: ignore[union-attr]

    def post_comment(self, repo: str, run: RunInfo, body: str) -> str:
        """Comment on the PR if there is one, else on the failing commit."""
        if run.pr_number:
            return self._req("POST", f"/repos/{repo}/issues/{run.pr_number}/comments",
                             json={"body": body}).json()["html_url"]
        return self._req("POST", f"/repos/{repo}/commits/{run.sha}/comments",
                         json={"body": body}).json()["html_url"]
