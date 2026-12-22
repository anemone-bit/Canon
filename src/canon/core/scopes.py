"""可见范围的定义处：目录前缀 → 具体目录集合。

权限的原子是**目录前缀**，父目录递归覆盖子目录；一条规则是 ``(prefix, allow)``，
判定某个目录时取**该角色匹配到的最长前缀**，按它的 ``allow`` 定，一条都匹配不到
就是不可见（默认拒绝）。多角色**按角色分别算完再取并集**——A 角色扣掉的目录
B 角色放行了照样可见，否则"多给一个角色反而少看到东西"，谁都想不通。

分区（见 ``zones.py``）只作展示标签，**不参与权限判定**，别在这里混用两套真相。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from canon.core.zones import normalize_rel_path

#: 全库。给 admin 用，也是"新增目录自动可见"的唯一写法。
ALL = "*"
#: 只有根级文档（README、规范说明这些），**不递归**。
ROOT = "."

#: 保留值
RESERVED: tuple[str, ...] = (ALL, ROOT)


def dir_for_path(rel_path: str) -> str:
    """一篇文档所在的目录。根级文档返回 ``.``（与 ``ROOT`` 前缀对得上）。"""
    path = normalize_rel_path(rel_path)
    if "/" not in path:
        return ROOT
    return path.rsplit("/", 1)[0]


def normalize_prefix(prefix: str) -> str:
    """规范化一条规则的前缀。保留值原样返回，其余按目录路径规范化。"""
    text = (prefix or "").strip()
    if text in RESERVED:
        return text
    text = normalize_rel_path(text).rstrip("/")
    if text in ("", "."):
        return ROOT
    return text


def matches(prefix: str, directory: str) -> bool:
    """这条前缀管不管这个目录。"""
    if prefix == ALL:
        return True
    if prefix == ROOT:
        return directory == ROOT  # 不递归
    if directory == ROOT:
        return False
    return directory == prefix or directory.startswith(prefix + "/")


def specificity(prefix: str) -> int:
    """越具体越大。``*`` 最低，``.`` 只比它高一点，其余按路径段数。"""
    if prefix == ALL:
        return 0
    if prefix == ROOT:
        return 1
    return prefix.count("/") + 2


Rule = tuple[str, bool]


def decide(directory: str, rules: Iterable[Rule]) -> tuple[bool, Rule | None]:
    """单角色判定：返回（可见吗，决定它的那条规则）。

    没有任何规则命中 → 不可见，第二个返回值是 ``None``（默认拒绝）。
    """
    winner: Rule | None = None
    best = -1
    for prefix, allow in rules:
        if not matches(prefix, directory):
            continue
        score = specificity(prefix)
        if score > best:
            best, winner = score, (prefix, allow)
    return (bool(winner and winner[1]), winner)


def visible_dirs(dirs: Iterable[str], rules: Iterable[Rule]) -> frozenset[str]:
    """单角色：把规则展开成具体目录集合。"""
    rules = list(rules)
    return frozenset(d for d in dirs if decide(d, rules)[0])


def visible_dirs_multi(
    dirs: Iterable[str], rules_by_role: Mapping[str, Sequence[Rule]]
) -> frozenset[str]:
    """多角色：**按角色分别算完再并集**。"""
    dirs = list(dirs)
    out: set[str] = set()
    for rules in rules_by_role.values():
        out |= visible_dirs(dirs, rules)
    return frozenset(out)


def unrestricted(rules_by_role: Mapping[str, Sequence[Rule]]) -> bool:
    """任一角色是"全库放行且自己没扣掉任何目录" → 这个人不受目录限制。

    按**角色**判断，不是拍平判断：A 角色扣掉某个目录，不该影响 B 角色的全库放行
    （并集语义）。查询层据此省掉那道 WHERE。
    """
    for rules in rules_by_role.values():
        rules = tuple(rules)
        if (ALL, True) in rules and all(allow for _, allow in rules):
            return True
    return False


def explain(directory: str, rules_by_role: Mapping[str, Sequence[Rule]]) -> str:
    """一句人话说清"他为什么看得见/看不见这个目录"（排查出口）。"""
    hits: list[str] = []
    for role, rules in sorted(rules_by_role.items()):
        ok, rule = decide(directory, rules)
        if rule is None:
            hits.append(f"{role}：没有任何规则命中，默认不可见")
        elif rule[0] == directory:
            hits.append(f"{role}：{'放行' if ok else '扣掉'}（规则就写在这个目录上）")
        else:
            verb = "放行" if ok else "扣掉"
            label = "全库" if rule[0] == ALL else f"`{rule[0]}`"
            hits.append(f"{role}：{verb}（继承自 {label}）")
    visible = any(decide(directory, rules)[0] for rules in rules_by_role.values())
    head = "可见" if visible else "不可见"
    return f"{head} —— " + "；".join(hits) if hits else f"{head} —— 该账号没有任何角色"
