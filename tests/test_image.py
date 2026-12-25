"""镜像的静态约定：真构建在「验收与上线」里用 docker 做。"""

from __future__ import annotations

import http.server
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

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


def test_changing_the_source_does_not_reinstall_or_reship_the_dependencies():
    """依赖那一层只跟 uv.lock 走：改一行代码，不该重新联网装一遍，也不该让人重新拉一遍。"""
    _, _, py, final = re.split(r"^FROM ", (DEPLOY / "Dockerfile").read_text(encoding="utf-8"), flags=re.M)
    deps = py[: py.index("--no-install-project")]
    assert "COPY pyproject.toml uv.lock ./" in deps
    assert "src/" not in deps and "--from=web" not in deps
    assert "rm -f uv_cache.json" in py, "它记着源码的修改时间，留着的话虚拟环境那一层每次都不一样"
    assert "COPY --from=py /app/.venv /app/.venv" in final
    assert not re.search(r"^COPY --from=py /app /app", final, re.M), "虚拟环境要单独一层"


def test_the_npm_lockfile_points_at_the_official_registry():
    """npm 只替换 registry.npmjs.org 的地址；锁成别的镜像，Dockerfile 的 NPM_REGISTRY 就不起作用了。"""
    lock = json.loads((DEPLOY.parent / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    assert {urlsplit(p["resolved"]).netloc for p in lock["packages"].values() if "resolved" in p} == {"registry.npmjs.org"}


@pytest.mark.parametrize(("status", "code"), [(200, 0), (503, 1), (None, 1)])
def test_the_health_check_reports_what_the_ready_probe_says(status, code):
    """把 HEALTHCHECK 那条命令原样拿出来跑。设了代理也不能绕到代理上去问自己。"""
    found = re.search(r"^HEALTHCHECK (.*?)CMD (\[.*?\])$", (DEPLOY / "Dockerfile").read_text(encoding="utf-8"), re.M | re.S)
    assert "--start-period=5m" in found[1], "第一次建索引要时间；过了只是显示 unhealthy，不会重启"
    program, *args = json.loads(found[2])
    assert program == "python"
    seen = []

    class Probe(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(status)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Probe)
    port = server.server_port
    if status is None:
        server.server_close()
    else:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {**os.environ, "HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}
    proc = subprocess.run([sys.executable, *(a.replace("8080", str(port)) for a in args)], capture_output=True, env=env)
    if status is not None:
        server.shutdown()
        server.server_close()
        assert seen == ["/healthz/ready"]
    assert proc.returncode == code, proc.stderr


@pytest.mark.parametrize("name", ["Dockerfile", "entrypoint.sh"])
def test_lf_only(name):
    assert b"\r\n" not in (DEPLOY / name).read_bytes()


@pytest.mark.skipif(SH is None, reason="没有 POSIX sh")
def test_entrypoint_parses_and_runs_bootstrap_then_serve():
    path = DEPLOY / "entrypoint.sh"
    assert subprocess.run([SH, "-n", str(path)], capture_output=True).returncode == 0
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    assert lines == ["set -e", "canon bootstrap", "exec canon serve --host 0.0.0.0 --port 8080"]
