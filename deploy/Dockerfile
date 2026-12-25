# 从仓库根目录构建：docker build -f deploy/Dockerfile -t canon .
# 连不上官方源时用 --build-arg 换基础镜像与 npm / PyPI 源
# （uv.lock 里锁的是 pypi.org 的下载地址，换不了源；PIP_INDEX_URL 只用来装 uv 本身）。
ARG NODE_IMAGE=node:24-slim
ARG PYTHON_IMAGE=python:3.14-slim

FROM ${NODE_IMAGE} AS web
ARG NPM_REGISTRY=https://registry.npmjs.org/
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json frontend/
RUN cd frontend && npm ci --no-audit --no-fund --loglevel=error --registry="$NPM_REGISTRY"
COPY frontend/ frontend/
RUN mkdir -p src/canon/web/static && cd frontend && npm run build

FROM ${PYTHON_IMAGE} AS py
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG UV_VERSION=0.11.7
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv UV_COMPILE_BYTECODE=1
RUN pip install --no-cache-dir --index-url "$PIP_INDEX_URL" "uv==${UV_VERSION}"
WORKDIR /app
# 依赖单独一层：只改代码、uv.lock 没变时，不用重新下载和安装
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra llm --no-install-project
COPY LICENSE THIRD_PARTY_NOTICES.md ./
COPY src/ src/
COPY --from=web /app/src/canon/web/static/dist/ src/canon/web/static/dist/
# uv_cache.json 记着源码的修改时间，每次构建都不一样：不删，最终镜像里虚拟环境那一层就次次重推、重拉
RUN uv sync --frozen --no-dev --extra llm \
    && cd .venv/lib/python*/site-packages/canon-*.dist-info && rm -f uv_cache.json && sed -i '/uv_cache\.json/d' RECORD

FROM ${PYTHON_IMAGE}
# git：bare 仓库、线上副本与 git-http-backend；tini：转发信号、收 git 子进程；tzdata：时区设置生效。
# safe.directory：有的存储会把卷上文件的属主映射成别的 uid，git 会因「属主不对」拒绝工作；容器里只有这一个应用。
RUN apt-get update \
    && apt-get install -y --no-install-recommends git tini tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*' \
    && groupadd -g 10001 app \
    && useradd -u 10001 -g 10001 -m -d /home/app app \
    && mkdir -p /data && chown 10001:10001 /data
# 数据都在 /data 一个卷里：kb 是知识库，kb.git 是给人 clone / push 的远端，var 是索引、账号与备份
ENV TZ=Asia/Shanghai PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 \
    CANON_KB_ROOT=/data/kb CANON_BARE_REPO=/data/kb.git \
    CANON_DB_PATH=/data/var/index.db CANON_BACKUP_DIR=/data/var/backup
VOLUME /data
WORKDIR /app
COPY --from=py /app/.venv /app/.venv
COPY --from=py /app/pyproject.toml /app/uv.lock /app/LICENSE /app/THIRD_PARTY_NOTICES.md ./
COPY --from=py /app/src src
COPY deploy/entrypoint.sh deploy/entrypoint.sh
USER 10001:10001
EXPOSE 8080
# docker compose ps 里看得到健康状态（k8s 不认它，用自己的探针）。首次启动要建索引，5 分钟内没起来不算坏。
# 用 http.client 而不是 urllib：后者会照 HTTP_PROXY 绕到代理上去问自己
HEALTHCHECK --interval=15s --timeout=5s --start-period=5m --retries=3 \
    CMD ["python", "-c", "import http.client as h; c = h.HTTPConnection('127.0.0.1', 8080, timeout=4); c.request('GET', '/healthz/ready'); raise SystemExit(c.getresponse().status != 200)"]
# 经 sh 调用入口脚本：Windows 上 git add 会丢可执行位
ENTRYPOINT ["tini", "--", "sh", "/app/deploy/entrypoint.sh"]
