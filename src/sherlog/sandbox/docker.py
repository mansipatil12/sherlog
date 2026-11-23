"""Docker sandbox: a throwaway container with a *copy* of the repo.

No secrets are passed in, the network is off unless explicitly allowed, resources are capped,
and the host checkout is mounted read-only (the container works on a tmpfs copy).
"""
from __future__ import annotations

import shutil
import subprocess
import uuid

from ..config import SandboxConfig
from .base import SandboxResult, SandboxUnavailable


class DockerSandbox:
    def __init__(self, repo_dir: str, cfg: SandboxConfig):
        if not shutil.which("docker"):
            raise SandboxUnavailable("docker not found on PATH")
        self.repo_dir = repo_dir
        self.cfg = cfg

    def build_args(self, command: str, name: str, network: bool) -> list[str]:
        net = "bridge" if (network and self.cfg.allow_network) else "none"
        return [
            "docker", "run", "--rm", "--name", name,
            f"--network={net}", f"--memory={self.cfg.memory}", f"--cpus={self.cfg.cpus}",
            "--pids-limit=256", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "-v", f"{self.repo_dir}:/src:ro",
            "--tmpfs", "/work:rw,exec,size=1g",
            "-w", "/work", self.cfg.image,
            "sh", "-c", f"cp -a /src/. /work/ 2>/dev/null; {command}",
        ]

    def run(self, command: str, timeout: int = 60, network: bool = False) -> SandboxResult:
        timeout = min(timeout, self.cfg.timeout_seconds * 3)
        name = f"sherlog-{uuid.uuid4().hex[:10]}"
        try:
            p = subprocess.run(self.build_args(command, name, network), capture_output=True,
                               text=True, timeout=timeout, errors="replace")
            return SandboxResult(exit_code=p.returncode, output=(p.stdout or "") + (p.stderr or ""))
        except subprocess.TimeoutExpired as e:
            subprocess.run(["docker", "kill", name], capture_output=True)
            out = (e.stdout or b"")
            out = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
            return SandboxResult(exit_code=124, output=out, timed_out=True)


def create_sandbox(repo_dir: str, cfg: SandboxConfig):
    if not cfg.enabled:
        raise SandboxUnavailable("sandbox disabled in config")
    if cfg.backend != "docker":
        raise SandboxUnavailable(f"unknown sandbox backend {cfg.backend}")
    return DockerSandbox(repo_dir, cfg)
