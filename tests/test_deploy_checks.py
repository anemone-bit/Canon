"""``deploy.sh check``：ruff、后端测试、前端测试，**要跑才跑**。

部署（init / update / build）默认不带检查、直接构建——每次部署多等五分钟没人受得了。想在
部署前把关，自己先跑一遍 ``deploy/deploy.sh check``。

这几条会真的去跑 ``deploy.sh`` 的 check / update / build。**绝不能让它碰到真的 docker、
kubectl**：update 是会构建、推镜像、apply 的（写这几条测试时就这么误触发过一次构建）。所以
三道保险——PATH 最前面放假的 docker / kubectl（只记账、不干活）、镜像仓库写成不存在的域名、
namespace 写成不存在的名字。
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from test_deploy import BASH, BOTS_SWITCH, DEPLOY, LARK_SECRETS, ROOT, clean_env, conf_lines, needs_bash

SAFE_ENV = """\
NAMESPACE=canon-test-does-not-exist
IMAGE=registry.invalid/canon
HOST=kb.example.com
"""

FAKE_TOOLS = ("docker", "kubectl", "npm")

#: 「会下手」的假 kubectl（apply / update / init 要靠它走完）：记账之外还
#:   - ``create secret generic … --dry-run=client -o yaml`` 照着 --from-literal 吐一份 Secret 清单，
#:   - ``apply -f -`` 把收到的清单存成 applied-N.yaml，供测试检查「真正 apply 上去的是什么」，
#:   - ``get deploy canon`` 回一个镜像名，其余一律成功。
#: 一样只在 tmp_path 里干活，碰不到真集群。
FAKE_CLUSTER_KUBECTL = r"""
echo "kubectl $@" >> "__T__/calls.log"
case " $* " in
*" create secret generic "*)
    echo "kind: Secret"; echo "stringData:"
    for a in "$@"; do
        case "$a" in --from-literal=*) kv=${a#--from-literal=}; echo "  ${kv%%=*}: \"${kv#*=}\"" ;; esac
    done ;;
*" apply -f - "*)
    n=$(ls "__T__"/applied-*.yaml 2>/dev/null | wc -l); cat > "__T__/applied-$n.yaml" ;;
*" get deploy canon "*) printf "%s" "registry.invalid/canon:fixed" ;;
*" get secret canon-key "*) [ ! -f "__T__/no-key" ] || exit 1 ;;
esac
exit 0
"""


def _stub(path: Path, *lines: str) -> None:
    path.write_text("\n".join(("#!/bin/sh", *lines, "")), encoding="utf-8", newline="\n")
    path.chmod(0o755)


def _sandbox(tmp_path, python_exit: int = 1, conf: str = "", cluster: bool = False) -> tuple[dict[str, str], Path]:
    """假的 python / docker / kubectl / npm：只把被叫去干什么记进 calls.log。
    ``cluster=True`` 时 kubectl 换成上面那个会吐清单、存 apply 内容的版本，docker 也换成「构建 / 推送都成功」的
    （update / init 才能走到写 Secret 那一步）；两个假货都只在 tmp_path 里记账。"""
    conf_file = tmp_path / "deploy.env"
    conf_file.write_text(SAFE_ENV + conf, encoding="utf-8")
    log = tmp_path / "calls.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir / "fakepy", f'echo "python $@" >> "{log.as_posix()}"', f"exit {python_exit}")
    for tool in FAKE_TOOLS:
        _stub(bin_dir / tool, f'echo "{tool} $@" >> "{log.as_posix()}"', "exit 1")
    if cluster:
        _stub(bin_dir / "kubectl", *FAKE_CLUSTER_KUBECTL.replace("__T__", tmp_path.as_posix()).splitlines())
        # 构建要成功：``git archive | docker build -`` 得把标准输入读完，否则 git 会吃 SIGPIPE、pipefail 让整条失败
        _stub(
            bin_dir / "docker",
            f'echo "docker $@" >> "{log.as_posix()}"',
            'case "$1" in build) cat > /dev/null ;; esac',
            "exit 0",
        )
    env = clean_env(
        CANON_DEPLOY_ENV=str(conf_file),
        CHECK_PYTHON=(bin_dir / "fakepy").as_posix(),
        PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
    )
    return env, log


def _shadowed(env) -> bool:
    """bash 在这份 PATH 上先找到的 docker / kubectl 是不是我们放的假货。"""
    for tool in ("docker", "kubectl"):
        # 让 bash 自己去读它找到的那个文件（它给的是 /tmp/… 这种 MSYS 路径，Python 认不得）：
        # 假货的脚本里有 calls.log 这几个字，真的 docker.exe 里没有。
        probe = subprocess.run(
            [BASH, "-c", f'grep -q calls.log "$(command -v {tool})"'], capture_output=True, env=env
        )
        if probe.returncode != 0:
            return False
    return True


def _run_deploy(tmp_path, *args, python_exit: int = 1, conf: str = "", cluster: bool = False, **extra_env):
    env, log = _sandbox(tmp_path, python_exit, conf, cluster)
    env.update(extra_env)
    assert _shadowed(env), "假的 docker / kubectl 没垫到前面：不跑，免得碰到真的"
    proc = subprocess.run(
        [BASH, str(DEPLOY / "deploy.sh"), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )
    return proc, (log.read_text(encoding="utf-8").splitlines() if log.exists() else [])


@needs_bash
def test_a_failing_check_stops_before_the_later_checks(tmp_path):
    proc, calls = _run_deploy(tmp_path, "check", python_exit=1)
    assert proc.returncode != 0
    assert calls == ["python -m ruff check src tests"], "ruff 没过就停，不接着跑测试"


@needs_bash
def test_passing_checks_run_lint_then_backend_then_frontend_tests(tmp_path):
    proc, calls = _run_deploy(tmp_path, "check", python_exit=0)
    assert calls[:2] == ["python -m ruff check src tests", "python -m pytest -q -x -n auto"]
    assert len(calls) == 3 and calls[2].startswith("npm test"), calls
    assert proc.returncode != 0, "假的 npm 退出码是 1：前端测试不过，整个检查就不过"


@needs_bash
def test_update_goes_straight_to_the_build_without_running_the_checks(tmp_path):
    """默认命令（update）不带检查：第一件事就是构建。假的 docker 退出码是 1，脚本到这儿就停。"""
    proc, calls = _run_deploy(tmp_path, python_exit=1)
    assert not [c for c in calls if c.startswith(("python", "npm"))], calls
    assert len(calls) == 1 and calls[0].startswith("docker build "), calls
    assert "registry.invalid/canon:" in calls[0]
    assert proc.returncode != 0


@needs_bash
def test_build_alone_does_not_run_the_checks_either(tmp_path):
    proc, calls = _run_deploy(tmp_path, "build", python_exit=1)
    assert len(calls) == 1 and calls[0].startswith("docker build "), calls


def test_the_readme_says_the_checks_are_opt_in():
    text = (DEPLOY.parent / "docs/deployment.md").read_text(encoding="utf-8")
    assert "deploy/deploy.sh check" in text
    assert "默认不跑" in text
    assert "SKIP_CHECKS" not in text, "已经没有这个开关了"


def test_the_script_has_no_skip_switch_left():
    assert "SKIP_CHECKS" not in (DEPLOY / "deploy.sh").read_text(encoding="utf-8")


# ── Lark 通知：deploy.sh 认 LARK_* / NOTIFY_DIGEST_AT ─────────────────────────────
# 两个密钥与 LLM_* 一起写进 Secret canon-llm；摘要时刻进 ConfigMap；init / update / apply 动手前先自检。
# 下面都走 `apply`：不构建、不推镜像，只碰（假的）kubectl。

NS = "canon-test-does-not-exist"
LLM_ONLY = {"LLM_PROVIDER": "openai", "LLM_API_KEY": "sk-sentinel-0011", "LLM_MODEL": "model-x"}


def _applied_texts(tmp_path) -> list[str]:
    return [p.read_text(encoding="utf-8") for p in sorted(tmp_path.glob("applied-*.yaml"))]


def _applied_docs(tmp_path) -> list[dict]:
    return [doc for text in _applied_texts(tmp_path) for doc in yaml.safe_load_all(text) if doc]


def _lark_notify_keys(configmap: dict) -> list[str]:
    """ConfigMap 里以 CANON_LARK_ 开头的键，除去机器人问答的总开关（它不是通知配置，见 test_deploy.BOTS_SWITCH）。"""
    return [k for k in configmap["data"] if k.startswith("CANON_LARK_") and k != BOTS_SWITCH]


def _create_calls(calls) -> list[str]:
    return [c for c in calls if " create secret " in c]


def _delete_calls(calls) -> list[str]:
    return [c for c in calls if " delete " in c]


@needs_bash
def test_lark_secrets_go_into_the_one_secret_and_never_into_the_configmap(tmp_path):
    conf = conf_lines(LARK_SECRETS) + "NOTIFY_DIGEST_AT=10:15\n"
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf, cluster=True)
    assert proc.returncode == 0, proc.stderr

    (create,) = _create_calls(calls)
    assert f"-n {NS} create secret generic canon-llm " in create, "还是同一个 Secret，不另起新的"
    for key, value in LARK_SECRETS.items():
        assert f"--from-literal=CANON_{key}={value}" in create, key
    assert not _delete_calls(calls)

    docs = _applied_docs(tmp_path)
    (secret,) = [d for d in docs if d["kind"] == "Secret"]
    assert secret["stringData"] == {f"CANON_{k}": v for k, v in LARK_SECRETS.items()}

    # 随清单 apply 上去的其它东西里，一个密钥值都不许有；非密钥的摘要时刻进了 ConfigMap
    manifests = "".join(t for t in _applied_texts(tmp_path) if "kind: Secret\n" not in t)
    assert "kind: ConfigMap" in manifests
    for key, value in LARK_SECRETS.items():
        assert value not in manifests, f"{key} 的值进了 ConfigMap / Deployment"
    (configmap,) = [d for d in docs if d["kind"] == "ConfigMap"]
    assert configmap["data"]["CANON_NOTIFY_DIGEST_AT"] == "10:15"
    assert not _lark_notify_keys(configmap)


@needs_bash
def test_only_lark_and_no_llm_writes_the_secret_instead_of_deleting_it(tmp_path):
    """一个 LLM_* 都没配、只配了 Lark：Secret 要写，不能删。"""
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf_lines(LARK_SECRETS), cluster=True)
    assert proc.returncode == 0, proc.stderr
    assert not _delete_calls(calls)
    (create,) = _create_calls(calls)
    assert "CANON_LLM_" not in create
    assert [d["kind"] for d in _applied_docs(tmp_path)].count("Secret") == 1
    # 只报键名（设置了哪些），不报值；没配模型就不说「模型配置已写进」
    assert "Lark 通知的密钥已写进 Secret canon-llm" in proc.stdout
    assert all(f"CANON_{key}" in proc.stdout for key in LARK_SECRETS)
    assert "模型配置已写进" not in proc.stdout


@needs_bash
def test_a_single_lark_value_is_enough_to_keep_the_secret(tmp_path):
    proc, calls = _run_deploy(tmp_path, "apply", conf="LARK_WEBHOOK=https://hook.example.invalid/x\n", cluster=True)
    assert proc.returncode == 0, proc.stderr
    (create,) = _create_calls(calls)
    assert create.count("--from-literal=") == 1
    assert "--from-literal=CANON_LARK_WEBHOOK=https://hook.example.invalid/x" in create
    assert not _delete_calls(calls)


@needs_bash
def test_llm_only_says_nothing_about_lark(tmp_path):
    """不配 Lark：Secret 里还是只有 CANON_LLM_*，命令行、提示一字不差，也不多说 Lark 的话。"""
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf_lines(LLM_ONLY), cluster=True)
    assert proc.returncode == 0, proc.stderr
    want = (
        f"kubectl -n {NS} create secret generic canon-llm --from-literal=CANON_LLM_PROVIDER=openai "
        "--from-literal=CANON_LLM_API_KEY=sk-sentinel-0011 --from-literal=CANON_LLM_MODEL=model-x "
        "--dry-run=client -o yaml"
    )
    assert _create_calls(calls) == [want]
    assert "模型配置已写进 Secret canon-llm\n" in proc.stdout
    assert "Lark" not in proc.stdout
    assert not _delete_calls(calls)
    configmap = next(d for d in _applied_docs(tmp_path) if d["kind"] == "ConfigMap")
    assert not _lark_notify_keys(configmap) and "CANON_NOTIFY_DIGEST_AT" not in configmap["data"]


@needs_bash
@pytest.mark.parametrize("conf", ["", "LARK_WEBHOOK=\nLARK_WEBHOOK_SECRET=\nLLM_API_KEY=\n"], ids=["nothing", "all-empty"])
def test_neither_llm_nor_lark_deletes_the_secret(tmp_path, conf):
    """两类都没有值（写成空也算没有）：删 Secret；不建、不 apply 任何 Secret。"""
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf, cluster=True)
    assert proc.returncode == 0, proc.stderr
    assert f"kubectl -n {NS} delete secret canon-llm --ignore-not-found" in calls
    assert not _create_calls(calls)
    assert "Secret" not in [d["kind"] for d in _applied_docs(tmp_path)]
    assert "已写进" not in proc.stdout


@needs_bash
@pytest.mark.parametrize("command", ["apply", "render"])
def test_no_secret_value_reaches_the_scripts_stdout_or_stderr(tmp_path, command):
    secrets = {**LARK_SECRETS, **LLM_ONLY}
    proc, _ = _run_deploy(tmp_path, command, conf=conf_lines(secrets), cluster=True)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip(), "没有输出的话，这条测试什么也没证明"
    for key, value in secrets.items():
        if key in ("LLM_PROVIDER", "LLM_MODEL"):
            continue  # provider / model 名不是密钥
        assert value not in proc.stdout and value not in proc.stderr, f"{key} 的值被打印了"


@needs_bash
@pytest.mark.parametrize("command", ["init", "update", "apply"])
@pytest.mark.parametrize(
    ("conf", "names", "sentinel"),
    [
        ("LARK_WEBHOOK=http://hook.example.invalid/sentinel-plain-0007\n", ["LARK_WEBHOOK"], "sentinel-plain-0007"),
        ("NOTIFY_DIGEST_AT=7:45pm\n", ["NOTIFY_DIGEST_AT"], "7:45pm"),
        ("NOTIFY_DIGEST_AT=9:30\n", ["NOTIFY_DIGEST_AT"], "=9:30"),  # 少写一位的 0，最常见的笔误
        # 应用只认小写的 https://（区分大小写），大写的 HTTPS:// 同样被静默当没配
        ("LARK_WEBHOOK=HTTPS://hook.example.invalid/sentinel-upper-0019\n", ["LARK_WEBHOOK"], "sentinel-upper-0019"),
    ],
    ids=["http-webhook", "digest-word", "digest-one-digit", "upper-webhook"],
)
def test_a_misconfigured_lark_setting_is_refused_before_anything_runs(tmp_path, command, conf, names, sentinel):
    """应用对这几种错配都是静默当没配：与其让通知悄悄发不出去，不如动手（构建、推镜像、apply）之前就拦下。"""
    proc, calls = _run_deploy(tmp_path, command, conf=conf, cluster=True)
    assert proc.returncode != 0
    assert calls == [], "拦下来之前不许碰 docker / kubectl"
    for name in names:
        assert name in proc.stderr, name
    assert sentinel not in proc.stderr and sentinel not in proc.stdout, "报问题时也不回显值"


@needs_bash
def test_every_lark_problem_is_reported_in_one_go(tmp_path):
    conf = "LARK_WEBHOOK=http://x.invalid/a\nNOTIFY_DIGEST_AT=25:00\n"
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf, cluster=True)
    assert proc.returncode != 0 and calls == []
    for name in ("LARK_WEBHOOK", "NOTIFY_DIGEST_AT"):
        assert name in proc.stderr, name


@needs_bash
@pytest.mark.parametrize(
    "conf",
    [
        "LARK_WEBHOOK='  https://hook.example.invalid/y'\n",
        "NOTIFY_DIGEST_AT=\n",
        "NOTIFY_DIGEST_AT=00:00\n",
        "NOTIFY_DIGEST_AT=23:59\n",
        "NOTIFY_DIGEST_AT=' 09:30 '\n",  # 应用先去首尾空白再看
        "NOTIFY_DIGEST_AT=' '\n",  # 只有空白 = 写成空 = 关
        "LARK_WEBHOOK='   '\n",  # 只有空白 = 没写
        "LARK_WEBHOOK=https://hook.example.invalid/x\nLARK_WEBHOOK_SECRET=s\n",
        "LARK_BOTS_ENABLED=0\n",
        "LARK_BOTS_ENABLED=1\n",
    ],
    ids=[
        "padded-https-webhook", "digest-off", "digest-midnight", "digest-last-minute", "digest-padded",
        "digest-blank", "webhook-blank", "webhook-with-signing-secret", "bots-off", "bots-on",
    ],
)
def test_valid_lark_settings_pass_the_self_check(tmp_path, conf):
    """自检别误伤：应用接受的写法（https、前面带空白、空串关摘要）都放行。"""
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf, cluster=True)
    assert proc.returncode == 0, proc.stderr
    assert any(" apply -f -" in c for c in calls)


@needs_bash
@pytest.mark.parametrize("command", ["init", "update", "apply"])
@pytest.mark.parametrize("value", ["2", "yes", "true", "on"])
def test_the_bots_switch_takes_only_0_or_1(tmp_path, command, value):
    """机器人问答的总开关：应用认 1 / true / yes / on，渲染进 ConfigMap 的却是原样的写法——所以这里只放 0 / 1，别的在动手之前拦下。"""
    proc, calls = _run_deploy(tmp_path, command, conf=f"LARK_BOTS_ENABLED={value}\n", cluster=True)
    assert proc.returncode != 0 and calls == [] and "LARK_BOTS_ENABLED" in proc.stderr, "拦在动手之前，报出变量名"


@needs_bash
def test_the_bots_switch_problem_is_reported_with_the_others_and_never_echoes_the_value(tmp_path):
    sentinel = "sentinel-bots-0042"
    conf = f"LARK_BOTS_ENABLED={sentinel}\nLARK_WEBHOOK=http://x.invalid/a\n"
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf, cluster=True)
    assert proc.returncode != 0 and calls == []
    for name in ("LARK_BOTS_ENABLED", "LARK_WEBHOOK"):
        assert name in proc.stderr, f"{name} 没一起报出来"
    assert sentinel not in proc.stderr and sentinel not in proc.stdout


@needs_bash
@pytest.mark.parametrize(("value", "want"), [("1", "1"), ("0", "0"), (" 1 ", "1"), ("", "0")], ids=["on", "off", "padded", "empty"])
def test_the_bots_switch_reaches_the_applied_configmap(tmp_path, value, want):
    """apply 上去的 ConfigMap 里是 0 / 1：首尾空白去掉、写成空 = 没写 = 0；整个过程自检放行。"""
    proc, _ = _run_deploy(tmp_path, "apply", conf=f"LARK_BOTS_ENABLED='{value}'\n", cluster=True)
    assert proc.returncode == 0, proc.stderr
    configmap = next(d for d in _applied_docs(tmp_path) if d["kind"] == "ConfigMap")
    assert configmap["data"]["CANON_LARK_BOTS_ENABLED"] == want


@needs_bash
def test_an_exported_bots_switch_is_ignored_and_does_not_trip_the_self_check(tmp_path):
    """本机 shell 里 export 的 LARK_BOTS_ENABLED（哪怕写得不合格）：不读，不拦，也打不开线上的开关。"""
    proc, _ = _run_deploy(tmp_path, "apply", conf=conf_lines(LLM_ONLY), cluster=True, LARK_BOTS_ENABLED="yes")
    assert proc.returncode == 0, proc.stderr
    assert "LARK_BOTS_ENABLED" not in proc.stderr
    configmap = next(d for d in _applied_docs(tmp_path) if d["kind"] == "ConfigMap")
    assert configmap["data"]["CANON_LARK_BOTS_ENABLED"] == "0"


@needs_bash
def test_the_bots_switch_check_leaves_render_and_check_alone(tmp_path):
    """render 只渲染、不拦；check 是 ruff / pytest / vitest，不往里加东西（主密钥由 apply 里的 ensure_key_secret 补）。"""
    for name in ("render", "check"):  # 每次都要一个新目录：沙盒会在里面建假命令
        (tmp_path / name).mkdir()
    proc, _ = _run_deploy(tmp_path / "render", "render", conf="LARK_BOTS_ENABLED=yes\n", cluster=True)
    assert proc.returncode == 0, proc.stderr
    proc, calls = _run_deploy(tmp_path / "check", "check", python_exit=0, conf="LARK_BOTS_ENABLED=1\n")
    assert calls[:2] == ["python -m ruff check src tests", "python -m pytest -q -x -n auto"], proc.stderr
    assert "LARK_BOTS_ENABLED" not in proc.stderr, "check 不看这个开关"


@needs_bash
def test_whitespace_only_lark_values_count_as_not_set_everywhere(tmp_path):
    """写 Secret、算哈希、自检、应用——四处对「有没有值」要一个口径：只有空白 = 没有。
    所以只有空白的 Lark 值既不会写出 Secret 的键，也挡不住「没有任何值 → 删 Secret」那条路；"""
    conf = "LARK_WEBHOOK='  '\nLARK_WEBHOOK_SECRET='   '\n"
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf, cluster=True)
    assert proc.returncode == 0, proc.stderr
    assert not _create_calls(calls)
    assert f"kubectl -n {NS} delete secret canon-llm --ignore-not-found" in calls


@needs_bash
def test_lark_values_are_written_to_the_secret_without_their_surrounding_whitespace(tmp_path):
    """应用读的时候本来就去首尾空白；脚本先去，Secret 里存的是干净的值。"""
    conf = "LARK_WEBHOOK=' https://hook.example.invalid/x '\nLARK_WEBHOOK_SECRET='\ts \t'\n"
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf, cluster=True)
    assert proc.returncode == 0, proc.stderr
    (create,) = _create_calls(calls)
    assert "--from-literal=CANON_LARK_WEBHOOK=https://hook.example.invalid/x " in create
    assert "--from-literal=CANON_LARK_WEBHOOK_SECRET=s " in create


@needs_bash
def test_lark_variables_exported_in_the_operators_shell_are_ignored(tmp_path):
    """shell 里 export 的 LARK_* 不许写进生产 Secret / ConfigMap，也不许让自检把锅甩给 deploy.env。
    （deploy.env 里没写任何 Lark 配置；LLM_* 照旧，这里不碰。）"""
    leaked = {
        "LARK_WEBHOOK": "http://exported-leak.invalid/x",  # 不是 https：自检会拦
        "NOTIFY_DIGEST_AT": "",  # 导出了一个空的：不能被当成「写成空 = 关摘要」
    }
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf_lines(LLM_ONLY), cluster=True, **leaked)
    assert proc.returncode == 0, proc.stderr
    assert "deploy.env" not in proc.stderr
    (create,) = _create_calls(calls)
    assert "CANON_LARK_" not in create and "exported-leak" not in create
    configmap = next(d for d in _applied_docs(tmp_path) if d["kind"] == "ConfigMap")
    assert "CANON_NOTIFY_DIGEST_AT" not in configmap["data"]
    assert "exported-leak" not in "".join(_applied_texts(tmp_path))
    assert "Lark" not in proc.stdout


@needs_bash
def test_an_exported_lark_secret_does_not_keep_the_secret_alive(tmp_path):
    """deploy.env 里什么都没配：就算 shell 里 export 了合格的 Lark 值，也照旧删 Secret，不是写。"""
    leaked = {"LARK_WEBHOOK": "https://hook.example.invalid/exported-leak", "LARK_WEBHOOK_SECRET": "b"}
    proc, calls = _run_deploy(tmp_path, "apply", cluster=True, **leaked)
    assert proc.returncode == 0, proc.stderr
    assert not _create_calls(calls)
    assert f"kubectl -n {NS} delete secret canon-llm --ignore-not-found" in calls


@needs_bash
def test_deploy_env_wins_over_an_exported_variable_of_the_same_name(tmp_path):
    proc, calls = _run_deploy(
        tmp_path, "apply", conf="LARK_WEBHOOK=https://file.example.invalid/h\nLARK_WEBHOOK_SECRET=secret_file\n",
        cluster=True, LARK_WEBHOOK="https://exported-leak.invalid/h", LARK_WEBHOOK_SECRET="secret_exported_leak",
    )
    assert proc.returncode == 0, proc.stderr
    (create,) = _create_calls(calls)
    assert "CANON_LARK_WEBHOOK=https://file.example.invalid/h " in create
    assert "CANON_LARK_WEBHOOK_SECRET=secret_file " in create
    assert "exported" not in create


@needs_bash
@pytest.mark.parametrize("command", ["update", "init"])
def test_update_and_init_reach_the_secret_step_when_the_config_is_fine(tmp_path, command):
    """成功路径：自检放行后，update / init 照常构建、推镜像、再写 Secret（密钥进去）、apply，带着新镜像。"""
    conf = conf_lines(LARK_SECRETS)
    proc, calls = _run_deploy(tmp_path, command, conf=conf, cluster=True)
    assert proc.returncode == 0, proc.stderr
    build, push = (i for i, c in enumerate(calls) if c.startswith(("docker build ", "docker push ")))
    (create,) = [i for i, c in enumerate(calls) if " create secret generic canon-llm " in c]
    assert build < push < create, calls
    assert not _delete_calls(calls)
    (secret,) = [d for d in _applied_docs(tmp_path) if d["kind"] == "Secret"]
    assert secret["stringData"] == {f"CANON_{k}": v for k, v in LARK_SECRETS.items()}
    image = calls[push].split(" ")[-1]
    assert image.startswith("registry.invalid/canon:")
    deployment = next(d for d in _applied_docs(tmp_path) if d["kind"] == "Deployment")
    assert deployment["spec"]["template"]["spec"]["containers"][0]["image"] == image
    assert "Lark 通知的密钥已写进 Secret canon-llm" in proc.stdout
    assert all(value not in proc.stdout + proc.stderr for value in LARK_SECRETS.values())


@needs_bash
def test_the_self_check_leaves_the_render_command_alone(tmp_path):
    """render 只是看一眼清单、不碰集群，不拦。"""
    proc, _ = _run_deploy(tmp_path, "render", conf="LARK_WEBHOOK=http://x.invalid/a\n", cluster=True)
    assert proc.returncode == 0, proc.stderr


# ── 主密钥的 Secret canon-key ────────────────────────────────────
# 假 kubectl 默认「canon-key 已存在」（所以上面的测试看不到任何新的 create）；放一个 no-key 文件就变成不存在。


@needs_bash
@pytest.mark.parametrize("command", ["apply", "update", "init"])
def test_the_master_key_secret_is_created_once_when_it_is_missing(tmp_path, command):
    (tmp_path / "no-key").touch()
    proc, calls = _run_deploy(tmp_path, command, conf=conf_lines(LARK_SECRETS), cluster=True)
    assert proc.returncode == 0, proc.stderr
    (create,) = [c for c in calls if " create secret generic canon-key " in c]
    assert "--dry-run" not in create, "直接 create：已存在时它自己会失败，绝不覆盖"
    (value,) = re.findall(r"--from-literal=CANON_SECRET_KEY=(\S+)", create)
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}=", value), "32 字节的 urlsafe-base64"
    assert value not in proc.stdout + proc.stderr and "canon-key" in proc.stdout
    assert calls.index(create) < next(i for i, c in enumerate(calls) if " create secret generic canon-llm " in c)


@needs_bash
def test_an_existing_master_key_secret_is_never_touched(tmp_path):
    proc, calls = _run_deploy(tmp_path, "apply", conf=conf_lines(LARK_SECRETS), cluster=True)
    assert proc.returncode == 0, proc.stderr
    assert [c.split("-n ")[1].split(" ", 1)[1] for c in calls if "canon-key" in c] == ["get secret canon-key"]


@needs_bash
def test_emptying_deploy_env_deletes_canon_llm_but_never_the_key(tmp_path):
    proc, calls = _run_deploy(tmp_path, "apply", cluster=True)  # 一个 LLM / LARK 值都没有
    assert proc.returncode == 0, proc.stderr
    assert [c for c in _delete_calls(calls) if "canon-llm" in c] and not [
        c for c in _delete_calls(calls) if "canon-key" in c
    ]
