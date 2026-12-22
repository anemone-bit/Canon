"""部署侧：清单渲染、脚本语法、compose、说明文档。

渲染走真 bash（PATH 上有就用；Windows 上用 Git 自带的那份）：`deploy.sh render` 不碰集群。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
ROOT = DEPLOY.parent


def _posix_shell(name: str) -> str | None:
    found = shutil.which(name)
    if found and "system32" not in found.lower():  # Windows 上 System32 里的 bash 是 WSL，不是我们要的
        return found
    git_exe = shutil.which("git")
    if git_exe:
        root = Path(git_exe).resolve().parent.parent
        for candidate in (root / "bin" / f"{name}.exe", root / "usr" / "bin" / f"{name}.exe"):
            if candidate.is_file():
                return str(candidate)
    return None


SH = _posix_shell("sh")
BASH = _posix_shell("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="没有 bash")

BASE_ENV = """\
NAMESPACE=kb
IMAGE=registry.example.com/tools/canon
HOST=kb.example.com
"""

#: Lark 通知机器人的两个密钥（deploy.env 里的名字；进 pod 时加 CANON_ 前缀）。值都是编造的、带哨兵字样，
#: 方便在输出里搜「有没有漏出来」。
LARK_SECRETS = {
    "LARK_WEBHOOK": "https://hook.example.invalid/open-apis/bot/v2/hook/sentinel-group-0001",
    "LARK_WEBHOOK_SECRET": "sentinel-group-signing-0002",
}
LLM_KEYS = ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "LLM_MAX_STEPS", "LLM_CONTEXT_TOKENS")
#: Lark / 飞书机器人问答的总开关（进 pod 的名字）。它也以 CANON_LARK_ 开头，但不是通知配置：
#: 「ConfigMap 里不许有 Lark 通知的东西」那几条断言要把它排除在外。
BOTS_SWITCH = "CANON_LARK_BOTS_ENABLED"


def conf_lines(values: dict[str, str]) -> str:
    return "".join(f"{key}={value}\n" for key, value in values.items())


def clean_env(**extra: str) -> dict[str, str]:
    """deploy.sh 读的是环境变量：本机 shell 里恰好有的 LARK_* / LLM_* / NOTIFY_DIGEST_AT 不许漏进来。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LARK_", "LLM_")) and k != "NOTIFY_DIGEST_AT"}
    env.update(extra)
    return env


def render_raw(
    tmp_path,
    extra: str = "",
    image_ref: str = "registry.example.com/tools/canon:2610141200-abcdef12",
    shell_env: dict[str, str] | None = None,
) -> str:
    """``shell_env``：模拟操作员本机 shell 里 export 了的变量（clean_env 清过之后再叠上去）。"""
    conf = tmp_path / "deploy.env"
    conf.write_text(BASE_ENV + extra, encoding="utf-8")
    env = clean_env(CANON_DEPLOY_ENV=str(conf), IMAGE_REF=image_ref, **(shell_env or {}))
    proc = subprocess.run(
        [BASH, str(DEPLOY / "deploy.sh"), "render"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert "@" not in re.sub(r"[\w.-]+@[\w.-]+", "", proc.stdout), "占位符没换干净"
    assert "# if:" not in proc.stdout and "# ifset:" not in proc.stdout
    return proc.stdout


def render(
    tmp_path,
    extra: str = "",
    image_ref: str = "registry.example.com/tools/canon:2610141200-abcdef12",
    shell_env: dict[str, str] | None = None,
):
    stdout = render_raw(tmp_path, extra, image_ref, shell_env)
    return {doc["kind"]: doc for doc in yaml.safe_load_all(stdout) if doc}


@needs_bash
def test_default_render_is_four_objects_without_ingress(tmp_path):
    docs = render(tmp_path)
    assert set(docs) == {"PersistentVolumeClaim", "ConfigMap", "Deployment", "Service"}
    pvc = docs["PersistentVolumeClaim"]
    assert "storageClassName" not in pvc["spec"]
    assert pvc["spec"]["resources"]["requests"]["storage"] == "5Gi"
    dep = docs["Deployment"]
    assert dep["metadata"]["namespace"] == "kb"
    assert dep["spec"]["replicas"] == 1 and dep["spec"]["strategy"]["type"] == "Recreate"
    pod = dep["spec"]["template"]["spec"]
    assert "imagePullSecrets" not in pod, "没写就不带"
    assert pod["securityContext"]["fsGroup"] == 10001
    (container,) = pod["containers"]
    assert container["image"] == "registry.example.com/tools/canon:2610141200-abcdef12"
    assert container["startupProbe"]["httpGet"]["path"] == "/healthz/live"
    assert container["readinessProbe"]["httpGet"]["path"] == "/healthz/ready"
    # requests / limits 的 cpu、memory 都写全
    res = container["resources"]
    assert set(res["requests"]) == {"cpu", "memory"} and set(res["limits"]) == {"cpu", "memory"}
    assert res["limits"] == {"cpu": "2", "memory": "2Gi"}
    assert re.fullmatch(r"[0-9a-f]{16}", dep["spec"]["template"]["metadata"]["annotations"]["canon/config-hash"])
    cm = docs["ConfigMap"]["data"]
    assert cm["CANON_BARE_REPO"] == "/data/kb.git"
    assert cm["CANON_ALLOWED_HOSTS"] == "kb.example.com"
    assert cm["CANON_PUBLIC_URL"] == "https://kb.example.com"
    assert "CANON_WRITEBACK_ENABLED" not in cm and "CANON_STARTER" not in cm, "没写就由应用自己定"
    assert cm["CANON_TRIAGE_ENABLED"] == "0", "贡献预处理默认关"
    assert cm["FORWARDED_ALLOW_IPS"] == "*"
    assert docs["Service"]["spec"]["ports"][0]["port"] == 80
    assert dep["metadata"]["labels"] == {"app": "canon"}


@needs_bash
def test_optional_bits_follow_the_env(tmp_path):
    docs = render(
        tmp_path,
        "STORAGE_CLASS=ceph-rbd\nPVC_SIZE=10Gi\nIMAGE_PULL_SECRET=regcred\nINGRESS_CLASS=nginx\nTLS_SECRET=kb-tls\n"
        "WRITEBACK_ENABLED=1\nTRIAGE_ENABLED=1\nSTARTER=0\n",
    )
    assert docs["PersistentVolumeClaim"]["spec"]["storageClassName"] == "ceph-rbd"
    assert docs["PersistentVolumeClaim"]["spec"]["resources"]["requests"]["storage"] == "10Gi"
    assert docs["Deployment"]["spec"]["template"]["spec"]["imagePullSecrets"] == [{"name": "regcred"}]
    ing = docs["Ingress"]
    assert ing["spec"]["ingressClassName"] == "nginx"
    assert ing["spec"]["tls"] == [{"hosts": ["kb.example.com"], "secretName": "kb-tls"}]
    notes = ing["metadata"]["annotations"]
    assert notes["nginx.ingress.kubernetes.io/proxy-body-size"] == "0"
    assert notes["nginx.ingress.kubernetes.io/proxy-request-buffering"] == "off"
    assert notes["nginx.ingress.kubernetes.io/proxy-buffering"] == "off"
    assert docs["ConfigMap"]["data"]["CANON_WRITEBACK_ENABLED"] == "1"
    assert docs["ConfigMap"]["data"]["CANON_TRIAGE_ENABLED"] == "1"
    assert docs["ConfigMap"]["data"]["CANON_STARTER"] == "0"


@needs_bash
def test_the_bots_switch_defaults_off_and_follows_deploy_env(tmp_path):
    """Lark / 飞书机器人问答的总开关：不写就是 0（照写回开关的写法）；写了照 deploy.env 进 ConfigMap；改它要让 pod 重启。"""
    assert render(tmp_path, "")["ConfigMap"]["data"]["CANON_LARK_BOTS_ENABLED"] == "0"
    assert render(tmp_path, "LARK_BOTS_ENABLED=1\n")["ConfigMap"]["data"]["CANON_LARK_BOTS_ENABLED"] == "1"
    assert render(tmp_path, "LARK_BOTS_ENABLED=\n")["ConfigMap"]["data"]["CANON_LARK_BOTS_ENABLED"] == "0", "写成空 = 没写"
    assert render(tmp_path, "LARK_BOTS_ENABLED=' 1 '\n")["ConfigMap"]["data"]["CANON_LARK_BOTS_ENABLED"] == "1", "首尾空白去掉"

    def h(extra):
        dep = render(tmp_path, extra)["Deployment"]
        return dep["spec"]["template"]["metadata"]["annotations"]["canon/config-hash"]

    assert h("LARK_BOTS_ENABLED=1\n") != h(""), "开关变了，配置哈希要跟着变，pod 才会重启去读它"
    assert h("LARK_BOTS_ENABLED=0\n") == h("")


@needs_bash
def test_a_bots_switch_exported_in_the_operators_shell_never_reaches_the_manifests(tmp_path):
    """这个开关和别的 LARK_* 一样只认 deploy.env：本机 shell 里恰好 export 了也不许把线上的机器人问答打开。"""
    data = render(tmp_path, shell_env={"LARK_BOTS_ENABLED": "1"})["ConfigMap"]["data"]
    assert data["CANON_LARK_BOTS_ENABLED"] == "0"
    data = render(tmp_path, "LARK_BOTS_ENABLED=1\n", shell_env={"LARK_BOTS_ENABLED": "0"})["ConfigMap"]["data"]
    assert data["CANON_LARK_BOTS_ENABLED"] == "1", "两边都有时，deploy.env 说了算"


@needs_bash
def test_ingress_without_tls(tmp_path):
    ing = render(tmp_path, "INGRESS_CLASS=nginx\n")["Ingress"]
    assert "tls" not in ing["spec"]


@needs_bash
def test_the_config_hash_moves_when_config_or_llm_secrets_change(tmp_path):
    def h(extra):
        dep = render(tmp_path, extra)["Deployment"]
        return dep["spec"]["template"]["metadata"]["annotations"]["canon/config-hash"]

    base = h("")
    assert h("") == base
    assert h("WRITEBACK_ENABLED=1\n") != base
    assert h("TRIAGE_ENABLED=1\n") != base
    assert h("LLM_API_KEY=sk-1\nLLM_MODEL=m\n") != base


@needs_bash
def test_the_config_hash_moves_when_a_lark_value_changes(tmp_path):
    """Lark 的值（两个密钥进 Secret、摘要时刻进 ConfigMap）一变，哈希就变——pod 才会重启去读新值。"""

    def h(extra):
        dep = render(tmp_path, extra)["Deployment"]
        return dep["spec"]["template"]["metadata"]["annotations"]["canon/config-hash"]

    base = h("")
    seen = {base}
    for key, value in LARK_SECRETS.items():
        first = h(f"{key}={value}\n")
        assert first not in seen, f"{key} 没让哈希变（或与别的键撞了）"
        seen.add(first)
        assert h(f"{key}={value}-rotated\n") != first, f"{key} 换了值，哈希没变"
        assert h(f"{key}=\n") == base, f"{key} 写成空等于没写，哈希不该变"
    on, off = h("NOTIFY_DIGEST_AT=10:00\n"), h("NOTIFY_DIGEST_AT=\n")
    assert len({base, on, off}) == 3, "不写 / 写时刻 / 写成空（关）是三种配置"


@needs_bash
def test_the_hash_input_is_unchanged_when_no_lark_value_is_set(tmp_path):
    """没配 Lark 密钥时，哈希的输入还是「ConfigMap 渲染结果 + 六行 LLM_* 指纹」，一字不差：
    脚本不会额外往哈希里加任何东西，只在配了 Lark 密钥时才多出几行。"""
    values = {"LLM_API_KEY": "sk-1", "LLM_MODEL": "m"}
    stdout = render_raw(tmp_path, conf_lines(values))
    configmap = stdout.split("---\n")[1]
    assert configmap.startswith("apiVersion: v1\nkind: ConfigMap\n")
    fingerprint = "".join(f"{key}={values.get(key, '')}\n" for key in LLM_KEYS)
    want = hashlib.sha256((configmap + fingerprint).encode("utf-8")).hexdigest()[:16]
    dep = next(doc for doc in yaml.safe_load_all(stdout) if doc and doc["kind"] == "Deployment")
    assert dep["spec"]["template"]["metadata"]["annotations"]["canon/config-hash"] == want


@needs_bash
def test_lark_non_secret_settings_reach_the_configmap_only_when_set(tmp_path):
    """NOTIFY_DIGEST_AT 进 ConfigMap（CANON_ 前缀）；不写就不出现，应用默认值生效。"""
    data = render(tmp_path)["ConfigMap"]["data"]
    assert "CANON_NOTIFY_DIGEST_AT" not in data

    data = render(tmp_path, "NOTIFY_DIGEST_AT=10:15\n")["ConfigMap"]["data"]
    assert data["CANON_NOTIFY_DIGEST_AT"] == "10:15", "要渲染成带引号的字符串（裸的 10:15 会被 YAML 当成数字）"


@needs_bash
def test_an_empty_digest_time_means_off_and_is_not_the_same_as_unset(tmp_path):
    """应用里「没设」= 默认 09:30、「设成空串」= 关。deploy.env 里写 NOTIFY_DIGEST_AT=（空）要原样带进 ConfigMap。"""
    unset = render(tmp_path)["ConfigMap"]["data"]
    off = render(tmp_path, "NOTIFY_DIGEST_AT=\n")["ConfigMap"]["data"]
    assert "CANON_NOTIFY_DIGEST_AT" not in unset
    assert off["CANON_NOTIFY_DIGEST_AT"] == ""


@needs_bash
def test_surrounding_whitespace_in_lark_values_is_ignored_like_the_app_does(tmp_path):
    """应用读这些值时都先去首尾空白：脚本也先去掉，渲染进 ConfigMap 的是干净的值，「只有空白」就是没写 / 写成空。"""
    data = render(tmp_path, "NOTIFY_DIGEST_AT=' 09:30 '\n")["ConfigMap"]["data"]
    assert data["CANON_NOTIFY_DIGEST_AT"] == "09:30"

    data = render(tmp_path, "NOTIFY_DIGEST_AT=' '\n")["ConfigMap"]["data"]
    assert data["CANON_NOTIFY_DIGEST_AT"] == "", "只有空白的摘要时刻 = 写成空 = 关"


@needs_bash
def test_lark_values_that_differ_only_in_whitespace_hash_the_same(tmp_path):
    """三处（写 Secret、算哈希、自检）对「有没有值」要一个口径：只有空白 = 没有；两头的空白不算值的一部分。"""

    def h(extra):
        dep = render(tmp_path, extra)["Deployment"]
        return dep["spec"]["template"]["metadata"]["annotations"]["canon/config-hash"]

    base = h("")
    for key in LARK_SECRETS:
        assert h(f"{key}='   '\n") == base, f"{key} 只有空白，等于没写"
        assert h(f"{key}=' x '\n") == h(f"{key}=x\n"), f"{key} 两头的空白不该影响哈希"
    assert h("NOTIFY_DIGEST_AT=' 10:00 '\n") == h("NOTIFY_DIGEST_AT=10:00\n")


@needs_bash
def test_lark_variables_exported_in_the_operators_shell_never_reach_the_manifests(tmp_path):
    """shell 里 export 了同名变量也不许混进来。这几项只认 deploy.env；deploy.env 里写了，以 deploy.env 为准。"""
    leaked = {
        "LARK_WEBHOOK": "https://hook.example.invalid/exported-leak",
        "NOTIFY_DIGEST_AT": "",  # 导出了一个空的：不能被当成「写成空 = 关摘要」
    }
    base_hash = render(tmp_path)["Deployment"]["spec"]["template"]["metadata"]["annotations"]["canon/config-hash"]
    docs = render(tmp_path, shell_env=leaked)
    data = docs["ConfigMap"]["data"]
    assert "CANON_NOTIFY_DIGEST_AT" not in data
    assert docs["Deployment"]["spec"]["template"]["metadata"]["annotations"]["canon/config-hash"] == base_hash

    # 两边都有时，deploy.env 说了算
    docs = render(tmp_path, "NOTIFY_DIGEST_AT=10:15\n", shell_env={"NOTIFY_DIGEST_AT": "11:11"})
    assert docs["ConfigMap"]["data"]["CANON_NOTIFY_DIGEST_AT"] == "10:15"


@needs_bash
def test_lark_secret_values_appear_nowhere_in_the_rendered_manifests(tmp_path):
    """两个密钥只进 Secret：渲染出来的清单（ConfigMap、Deployment……）里连值带键名都不许有"""
    stdout = render_raw(tmp_path, conf_lines(LARK_SECRETS) + "LLM_API_KEY=sk-sentinel-0011\n")
    for key, value in LARK_SECRETS.items():
        assert value not in stdout, f"{key} 的值进了渲染结果"
    assert "sk-sentinel-0011" not in stdout
    docs = {doc["kind"]: doc for doc in yaml.safe_load_all(stdout) if doc}
    assert "Secret" not in docs, "Secret 不在清单模板里：它由 deploy.sh 现生成现 apply"
    for key in LARK_SECRETS:
        assert f"CANON_{key}" not in docs["ConfigMap"]["data"], key


@needs_bash
def test_the_deployment_still_reads_the_one_secret_canon_llm(tmp_path):
    """Lark 密钥与模型密钥同在 Secret canon-llm：不为 Lark 多开一个 Secret（主密钥 canon-key 是另一回事，见下）。"""
    container = render(tmp_path, conf_lines(LARK_SECRETS))["Deployment"]["spec"]["template"]["spec"]["containers"][0]
    assert container["envFrom"] == [
        {"configMapRef": {"name": "canon-config"}},
        {"secretRef": {"name": "canon-llm", "optional": True}},
        {"secretRef": {"name": "canon-key", "optional": True}},
    ]


@needs_bash
def test_scripts_parse():
    assert subprocess.run([BASH, "-n", str(DEPLOY / "deploy.sh")], capture_output=True).returncode == 0


def test_deploy_files_keep_lf():
    files = [DEPLOY / "deploy.sh", DEPLOY / "deploy.env.example", *sorted((DEPLOY / "k8s").glob("*.yaml"))]
    for path in files:
        assert b"\r\n" not in path.read_bytes(), path.name


def test_the_env_example_lists_every_knob():
    text = (DEPLOY / "deploy.env.example").read_text(encoding="utf-8")
    for key in (
        "KUBE_CONTEXT", "NAMESPACE", "STORAGE_CLASS", "PVC_SIZE", "IMAGE", "IMAGE_PULL_SECRET",
        "PLATFORM", "HOST", "PUBLIC_URL", "INGRESS_CLASS", "TLS_SECRET", "WRITEBACK_ENABLED", "STARTER", "TRIAGE_ENABLED", "LLM_PROVIDER",
        "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "NODE_IMAGE", "PYTHON_IMAGE", "PIP_INDEX_URL", "NPM_REGISTRY",
        *LARK_SECRETS, "NOTIFY_DIGEST_AT", "LARK_BOTS_ENABLED",
    ):
        assert re.search(rf"^#? ?{key}=", text, re.M), key


def test_the_env_example_says_how_lark_settings_work():
    """示例里的 Lark 块讲清：密钥与非密钥的去处、https 规则、摘要怎么关。"""
    text = (DEPLOY / "deploy.env.example").read_text(encoding="utf-8")
    block = text[text.index("Lark"):]
    for phrase in ("Secret canon-llm", "ConfigMap", "https://", "一起", "NOTIFY_DIGEST_AT=（空）", "单引号"):
        assert phrase in block, phrase


@needs_bash
def test_the_lark_block_of_the_env_example_works_when_uncommented(tmp_path):
    """把示例里的 Lark 行去掉注释号、原样当 deploy.env 用：要能被 shell 读进去，值也到得了该去的地方。"""
    text = (DEPLOY / "deploy.env.example").read_text(encoding="utf-8")
    lines = [
        re.sub(r"^# ", "", line)
        for line in text.splitlines()
        if re.match(r"# (LARK_[A-Z_]+|NOTIFY_DIGEST_AT)=", line)
    ]
    assert len(lines) == len(LARK_SECRETS) + 2, lines  # 两个密钥、摘要时刻，再加机器人问答的总开关
    docs = render(tmp_path, "\n".join(lines) + "\n")
    data = docs["ConfigMap"]["data"]
    assert re.fullmatch(r"\d\d:\d\d", data["CANON_NOTIFY_DIGEST_AT"])
    assert data[BOTS_SWITCH] == "0", "示例里的开关写的是 0（关）：原样取消注释也不会把机器人问答打开"


@needs_bash
def test_lark_secrets_never_land_in_the_configmap(tmp_path):
    """webhook 地址与密钥是口令：k8s 上放 Secret，渲染出来的 ConfigMap 里一个都不许有（注释里的说明不算）。"""
    data = render(tmp_path)["ConfigMap"]["data"]
    for key in (
        "CANON_LARK_WEBHOOK", "CANON_LARK_WEBHOOK_SECRET",
    ):
        assert key not in data, key


@needs_bash
def test_the_deployment_imports_the_master_key_secret_as_optional(tmp_path):
    container = render(tmp_path)["Deployment"]["spec"]["template"]["spec"]["containers"][0]
    env_from = container["envFrom"]
    assert {"secretRef": {"name": "canon-key", "optional": True}} in env_from
    assert {"secretRef": {"name": "canon-llm", "optional": True}} in env_from
