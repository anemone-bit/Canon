"""镜像的静态约定：真构建在「验收与上线」里用 docker 做。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from test_deploy import SH

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"


def test_dockerfile_contract():
    text = (DEPLOY / "Dockerfile").read_text(encoding="utf-8")
    for needle in (
        "ARG NODE_IMAGE=",
        "ARG PYTHON_IMAGE=",
        "npm ci",
        "npm run build",
        "uv sync --frozen --no-dev --extra llm",
        "git tini tzdata",
        "safe.directory",
        "USER 10001:10001",
        "EXPOSE 8080",
        'ENTRYPOINT ["tini", "--", "sh", "/app/deploy/entrypoint.sh"]',
        "chown 10001:10001 /data",
    ):
        assert needle in text, needle


@pytest.mark.parametrize("name", ["Dockerfile", "entrypoint.sh"])
def test_lf_only(name):
    assert b"\r\n" not in (DEPLOY / name).read_bytes()


@pytest.mark.skipif(SH is None, reason="没有 POSIX sh")
def test_entrypoint_parses_and_runs_bootstrap_then_serve():
    path = DEPLOY / "entrypoint.sh"
    assert subprocess.run([SH, "-n", str(path)], capture_output=True).returncode == 0
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    assert lines == ["set -e", "canon bootstrap", "exec canon serve --host 0.0.0.0 --port 8080"]
