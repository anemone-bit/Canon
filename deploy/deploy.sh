#!/usr/bin/env bash
# 部署到 Kubernetes（Linux / macOS / Git Bash 都能跑）。配置读 deploy/deploy.env。
#
#   deploy/deploy.sh init          首次：预检 → 构建并推送镜像 → apply 全部清单 → 等 rollout → 打印下一步
#   deploy/deploy.sh               更新（= update）：构建并推送镜像 → apply（带新镜像）→ 等 rollout
#   deploy/deploy.sh apply         只改了 deploy.env（比如打开写回）：用集群里现在的镜像重新 apply
#   deploy/deploy.sh build         只构建并推送镜像，打印镜像名
#   deploy/deploy.sh check         跑检查（ruff、后端测试、前端测试），约 5 分钟；部署默认不跑，要把关就先跑它
#   deploy/deploy.sh render        只渲染清单到标准输出（不碰集群）
#   deploy/deploy.sh status        pod 状态与最近日志
#   deploy/deploy.sh canon <…>    在 pod 里跑 canon（建号、签 token、writeback status……）
#   deploy/deploy.sh backup        把 pod 里最新一份 index.db 备份拷到 var/k8s-backup/
#
# 镜像只从已提交的内容构建（git archive HEAD）。
set -euo pipefail
cd "$(dirname "$0")/.."
# Git Bash 会把 /data/... 这类参数改写成 Windows 路径，kubectl exec / cp 就找不到文件了
export MSYS_NO_PATHCONV=1

CONF=${CANON_DEPLOY_ENV:-deploy/deploy.env}
[ -f "$CONF" ] || { echo "缺 $CONF：cp deploy/deploy.env.example deploy/deploy.env 后填好" >&2; exit 1; }
# Lark 通知只有一个群机器人，两个密钥（webhook 地址本身就是口令）：和 LLM_* 同一待遇——deploy.env 里写 LARK_XXX，
# 进 pod 叫 CANON_LARK_XXX，写进同一个 Secret canon-llm（Deployment 的 envFrom 读的就是它）。
# NOTIFY_DIGEST_AT 不是密钥，进 ConfigMap（见 k8s/configmap.yaml），不在这个列表里。
LARK_KEYS=(LARK_WEBHOOK LARK_WEBHOOK_SECRET)
# Lark 这几项只认 deploy.env：shell 里恰好 export 的同名变量不许混进线上的 Secret / ConfigMap，所以读 deploy.env 之前先清掉。
# LARK_BOTS_ENABLED（Lark / 飞书机器人问答的总开关）不是通知配置，也一样只认 deploy.env：shell 里恰好有它，不许把线上的机器人问答打开。
# （LLM_* 没有这层隔离，保持原样。）
unset "${LARK_KEYS[@]}" NOTIFY_DIGEST_AT LARK_BOTS_ENABLED
# shellcheck source=/dev/null
. "$CONF"
# 应用读这些值时都先去掉首尾空白（只有空白 = 没配）。这里先去掉，写 Secret、算哈希、自检、渲染 ConfigMap
# 看到的就是同一个口径，渲染进 YAML 的也是干净的值。没定义的不动（「没写」与「写成空」要分得开）。
trim_var() {
    [ -n "${!1+x}" ] || return 0
    local v=${!1}
    v=${v#"${v%%[![:space:]]*}"}
    v=${v%"${v##*[![:space:]]}"}
    printf -v "$1" '%s' "$v"
}
for _k in "${LARK_KEYS[@]}" NOTIFY_DIGEST_AT LARK_BOTS_ENABLED; do trim_var "$_k"; done
unset _k
: "${NAMESPACE:?deploy.env 里要填 NAMESPACE}" "${IMAGE:?deploy.env 里要填 IMAGE}" "${HOST:?deploy.env 里要填 HOST}"
: "${KUBE_CONTEXT:=}" "${PVC_SIZE:=5Gi}" "${STORAGE_CLASS:=}"
: "${IMAGE_PULL_SECRET:=}" "${PLATFORM:=linux/amd64}" "${INGRESS_CLASS:=}" "${TLS_SECRET:=}"
: "${PUBLIC_URL:=https://$HOST}" "${WRITEBACK_ENABLED:=}" "${STARTER:=}" "${TRIAGE_ENABLED:=0}" "${LARK_BOTS_ENABLED:=0}"
LLM_KEYS=(LLM_PROVIDER LLM_BASE_URL LLM_API_KEY LLM_MODEL LLM_MAX_STEPS LLM_CONTEXT_TOKENS)

kc() { kubectl ${KUBE_CONTEXT:+--context "$KUBE_CONTEXT"} -n "$NAMESPACE" "$@"; }
kc_global() { kubectl ${KUBE_CONTEXT:+--context "$KUBE_CONTEXT"} "$@"; }

sed_escape() { printf '%s' "$1" | sed -e 's/[|&\\]/\\&/g'; }

# 行尾 "  # if:VAR" 的行只在 VAR 非空时保留；"  # ifset:VAR" 的行只要 VAR 有定义就保留（写成空串也算，
# 用来区分「没写」与「写成空」）；@VAR@ 换成值
render_one() {
    local line var
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ $line =~ ^(.*[^[:space:]])[[:space:]]+#\ if(set)?:([A-Z_]+)$ ]]; then
            var=${BASH_REMATCH[3]}
            if [ -n "${BASH_REMATCH[2]}" ]; then
                [ -n "${!var+x}" ] || continue
            else
                [ -n "${!var:-}" ] || continue
            fi
            line=${BASH_REMATCH[1]}
        fi
        printf '%s\n' "$line"
    done <"$1" | sed \
        -e "s|@NAMESPACE@|$(sed_escape "$NAMESPACE")|g" \
        -e "s|@HOST@|$(sed_escape "$HOST")|g" \
        -e "s|@PUBLIC_URL@|$(sed_escape "$PUBLIC_URL")|g" \
        -e "s|@WRITEBACK_ENABLED@|$(sed_escape "$WRITEBACK_ENABLED")|g" \
        -e "s|@STARTER@|$(sed_escape "$STARTER")|g" \
        -e "s|@TRIAGE_ENABLED@|$(sed_escape "$TRIAGE_ENABLED")|g" \
        -e "s|@LARK_BOTS_ENABLED@|$(sed_escape "$LARK_BOTS_ENABLED")|g" \
        -e "s|@NOTIFY_DIGEST_AT@|$(sed_escape "${NOTIFY_DIGEST_AT-}")|g" \
        -e "s|@STORAGE_CLASS@|$(sed_escape "$STORAGE_CLASS")|g" \
        -e "s|@PVC_SIZE@|$(sed_escape "$PVC_SIZE")|g" \
        -e "s|@IMAGE_PULL_SECRET@|$(sed_escape "$IMAGE_PULL_SECRET")|g" \
        -e "s|@IMAGE_REF@|$(sed_escape "$IMAGE_REF")|g" \
        -e "s|@CONFIG_HASH@|$(sed_escape "${CONFIG_HASH:-}")|g" \
        -e "s|@INGRESS_CLASS@|$(sed_escape "$INGRESS_CLASS")|g" \
        -e "s|@TLS_SECRET@|$(sed_escape "$TLS_SECRET")|g"
}

llm_fingerprint() {
    local k
    for k in "${LLM_KEYS[@]}"; do printf '%s=%s\n' "$k" "${!k:-}"; done
}

# Lark 密钥的指纹：只列有值的。一个都没配 Lark 密钥时什么也不输出，即脚本不会往哈希输入里额外加任何东西
# （ConfigMap 模板本身改了——比如它的注释——哈希照样会变，那是另一回事）。
lark_fingerprint() {
    local k
    for k in "${LARK_KEYS[@]}"; do
        if [ -n "${!k:-}" ]; then printf '%s=%s\n' "$k" "${!k}"; fi
    done
}

render() {
    : "${IMAGE_REF:=$IMAGE:preview}"
    CONFIG_HASH=$({ render_one deploy/k8s/configmap.yaml; llm_fingerprint; lark_fingerprint; } | sha256sum | cut -c1-16)
    local first=1 f
    for f in pvc configmap deployment service ${INGRESS_CLASS:+ingress}; do
        [ "$first" = 1 ] || echo '---'
        first=0
        render_one "deploy/k8s/$f.yaml"
    done
}

# Secret canon-llm：模型（LLM_*）与 Lark 通知机器人（LARK_*）的密钥都在这一个里。
# 有任何一个值就写（apply 是合并：deploy.sh 不管的键，比如别人手工加的，原样留着），一个都没有才删。
# 只报键名、不报值。
write_secret() {
    local args=() llm=0 lark=() k
    for k in "${LLM_KEYS[@]}"; do
        if [ -n "${!k:-}" ]; then
            args+=("--from-literal=CANON_$k=${!k}")
            llm=1
        fi
    done
    for k in "${LARK_KEYS[@]}"; do
        if [ -n "${!k:-}" ]; then
            args+=("--from-literal=CANON_$k=${!k}")
            lark+=("CANON_$k")
        fi
    done
    if [ ${#args[@]} -eq 0 ]; then
        kc delete secret canon-llm --ignore-not-found >/dev/null
        return
    fi
    kc create secret generic canon-llm "${args[@]}" --dry-run=client -o yaml | kc apply -f - >/dev/null
    [ "$llm" = 0 ] || echo "模型配置已写进 Secret canon-llm"
    [ ${#lark[@]} -eq 0 ] || echo "Lark 通知的密钥已写进 Secret canon-llm：${lark[*]}"
}

# Secret canon-key：系统设置里的密钥靠它加密。
# 不存在才建；存在就不碰，也永不删除——删了，后台存的密钥就都解不开了。单独一个 Secret：
# canon-llm 在 deploy.env 清空时会被整个删掉，主密钥不能跟着没。值不回显、不写进 deploy.env。
ensure_key_secret() {
    if kc get secret canon-key >/dev/null 2>&1; then
        return
    fi
    local key
    key=$(head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '\n')
    kc create secret generic canon-key "--from-literal=CANON_SECRET_KEY=$key" >/dev/null
    echo "已生成主密钥并建好 Secret canon-key（系统设置里的密钥靠它加密，别删）"
}

# 自检 Lark 配置：下面几种错配应用都只会「静默当没配」，通知悄悄发不出去，所以在 init / update / apply
# 动手（构建、推镜像、apply）之前就拦下。报哪个变量、哪里不对，绝不回显值（值可能是密钥）。
lark_check() {
    local bad=0 v
    v=${LARK_WEBHOOK:-} # 首尾空白开头已经去掉了（应用也是先去再看）
    if [ -n "$v" ] && [[ $v != https://* ]]; then
        echo "deploy.env：LARK_WEBHOOK 要以 https:// 开头（别的写法应用会当没配，通知发不出去）" >&2
        bad=1
    fi
    if [ -n "${NOTIFY_DIGEST_AT:-}" ] && ! [[ $NOTIFY_DIGEST_AT =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]]; then
        echo "deploy.env：NOTIFY_DIGEST_AT 要写成两位的 HH:MM（如 09:30，北京时间）；写成别的应用会退回默认的 09:30。要关掉每日摘要，写成空（NOTIFY_DIGEST_AT=）" >&2
        bad=1
    fi
    # 机器人问答的总开关：原样进 ConfigMap，应用只认 1 / true / yes / on 当开，别的都当关；这里只放 0 / 1，免得写了「2」以为开着
    if [ "$LARK_BOTS_ENABLED" != 0 ] && [ "$LARK_BOTS_ENABLED" != 1 ]; then
        echo "deploy.env：LARK_BOTS_ENABLED 只能写 0（关，默认）或 1（开）；yes / true / on 应用也认，但 2 这类别的写法会被当成关，为免写错，这里只放 0 / 1" >&2
        bad=1
    fi
    [ "$bad" = 0 ] || exit 1
}

# 检查：ruff → 后端测试 → 前端测试，哪一项不过都不往下走（set -e）。**部署默认不跑它**
# （init / update / build 直接构建，不想每次多等五分钟）；想在部署前把关，先自己跑一遍
# deploy/deploy.sh check。跑的是工作区里的代码。
check() {
    local py=${CHECK_PYTHON:-} p
    if [ -z "$py" ]; then
        for p in .venv/Scripts/python.exe .venv/bin/python; do
            [ -x "$p" ] && { py=$p; break; }
        done
    fi
    [ -n "$py" ] || { echo "检查：找不到 .venv 里的 python。先 uv sync" >&2; exit 1; }
    echo "检查 1/3：ruff"
    "$py" -m ruff check src tests
    # -n auto（pytest-xdist）：串行一遍要十几分钟，并行几分钟
    echo "检查 2/3：后端测试（pytest，并行）"
    "$py" -m pytest -q -x -n auto
    echo "检查 3/3：前端测试（vitest）"
    (cd frontend && npm test)
    echo "检查通过"
}

build() {
    [ -z "$(git status --porcelain)" ] || echo "（提示：工作区有未提交改动，不会进镜像）"
    IMAGE_REF="$IMAGE:$(date +%y%m%d%H%M)-$(git rev-parse --short=8 HEAD)"
    local args=(--platform "$PLATFORM" -f deploy/Dockerfile -t "$IMAGE_REF")
    local k
    for k in NODE_IMAGE PYTHON_IMAGE PIP_INDEX_URL NPM_REGISTRY; do
        [ -n "${!k:-}" ] && args+=(--build-arg "$k=${!k}")
    done
    git archive --format=tar HEAD | docker build "${args[@]}" -
    docker push "$IMAGE_REF"
    echo "镜像：$IMAGE_REF"
}

apply_all() {
    ensure_key_secret
    write_secret
    render | kc apply -f -
    kc rollout status deploy/canon --timeout=10m
}

gateway_hint() {
    cat <<EOF
没配 INGRESS_CLASS：不建 Ingress。请自己把 https://$HOST 指到 Service canon:80（namespace $NAMESPACE），并带上：
  - 响应不缓冲（问答是流式输出）
  - 读 / 写超时 3600 秒
  - 请求体大小不限、请求不缓冲（git 推送边传边收）
EOF
}

preflight() {
    local cmd
    for cmd in kubectl docker git sha256sum; do
        command -v "$cmd" >/dev/null || { echo "缺命令 $cmd" >&2; exit 1; }
    done
    kc_global get namespace "$NAMESPACE" >/dev/null || { echo "namespace $NAMESPACE 访问不了（kubeconfig / context 对吗？）" >&2; exit 1; }
    if [ -n "$IMAGE_PULL_SECRET" ] && ! kc get secret "$IMAGE_PULL_SECRET" >/dev/null 2>&1; then
        echo "namespace $NAMESPACE 里没有拉镜像的 secret $IMAGE_PULL_SECRET。建一个：" >&2
        echo "  kubectl -n $NAMESPACE create secret docker-registry $IMAGE_PULL_SECRET --docker-server=<镜像仓库> --docker-username=<账号> --docker-password=<密码>" >&2
        echo "（或在 deploy.env 里写 IMAGE_PULL_SECRET= 留空，不带 pull secret）" >&2
        exit 1
    fi
    echo "集群里的 ingressclass：" && kc_global get ingressclass 2>/dev/null || true
    echo "集群里的 storageclass：" && kc_global get storageclass 2>/dev/null || true
    [ -n "$INGRESS_CLASS" ] || gateway_hint
}

pod() { kc get pod -l app=canon -o jsonpath='{.items[0].metadata.name}'; }

case "${1:-update}" in
init)
    lark_check
    preflight
    build
    apply_all
    cat <<EOF

已部署。下一步：
  1. 确认 https://$HOST 已经指到 Service canon:80（Ingress 或你自己的网关）
  2. 首次启动自动建好了知识库和管理员，密码只打印这一次：
       deploy/deploy.sh status
  3. 已经有一个写好的知识库？见 docs/deployment.md 的「带着已有的知识库部署」
EOF
    ;;
update)
    lark_check
    build
    apply_all
    ;;
apply)
    lark_check
    IMAGE_REF=$(kc get deploy canon -o jsonpath='{.spec.template.spec.containers[0].image}')
    apply_all
    ;;
build) build ;;
check) check ;;
render) render ;;
status)
    kc get pod -l app=canon -o wide
    kc logs deploy/canon --tail=50 || true
    ;;
canon)
    shift
    tty=()
    [ -t 0 ] && tty=(-t)
    kc exec -i "${tty[@]}" deploy/canon -- /app/.venv/bin/canon "$@"
    ;;
backup)
    p=$(pod)
    latest=$(kc exec "$p" -- sh -c 'ls -1 /data/var/backup/index-*.db 2>/dev/null | tail -n 1')
    [ -n "$latest" ] || { echo "pod 里还没有备份（服务起来后每天一份）" >&2; exit 1; }
    mkdir -p var/k8s-backup
    kc cp "$p:$latest" "var/k8s-backup/$(basename "$latest")"
    echo "已拷到 var/k8s-backup/$(basename "$latest")"
    ;;
*)
    sed -n '2,14p' "$0"
    exit 2
    ;;
esac
