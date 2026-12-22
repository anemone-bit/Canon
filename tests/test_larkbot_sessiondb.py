"""会话快照的加密存取：纯函数，直接用 conftest 的 ``conn``。"""

import json
import sqlite3
import time

import pytest
from larkbot_helpers import RAW_KEY, base, ensure_role, make_bot

from canon.core import secretbox
from canon.larkbot import sessiondb
from canon.larkbot.sessiondb import Drop, Save, Snapshot, Stored
from canon.larkbot.sessions import Memo, SessionStore, key

MASTER = secretbox.parse_key(RAW_KEY)
K = key(1, "ou_a")
DAY = 86400.0
IDLE_MAX = 10080                      # 7 天：测试里要「不过期」时用


def history(question="问题", answer="答案"):
    return (
        {"role": "user", "content": question},
        {"role": "assistant", "content": ""},
        {"role": "tool", "tool": "get_doc", "args": {"basename": "crm-库表结构", "sections": ["a"]}},
        {"role": "assistant", "content": answer},
    )


def snap(question="问题", answer="答案", summary="", compacted=False):
    return Snapshot(history(question, answer), summary, (Memo(question, ("doc",), ("program/databases",), "om_c1"),), compacted)


def save(k=K, *, question="问题", epoch=0, version=1, used_at=1000.0):
    return Save(k, snap(question), used_at, epoch, version)


def bots(conn, tmp_path, *specs):
    """按 ``dict(keep_context=…, idle_minutes=…)`` 各建一个机器人；回它们的 id。"""
    b = base(tmp_path)
    ensure_role(conn, "support", ["program"])
    return [
        make_bot(conn, b, f"机器人{i}", app_id=f"cli_test{i:04d}", **{"keep_context": True, **spec}).id
        for i, spec in enumerate(specs)
    ]


def rows(conn):
    return [tuple(r) for r in conn.execute("SELECT bot_id, chat_id, open_id, epoch, used_at, version FROM bot_session ORDER BY bot_id, chat_id, open_id")]


def test_aad_names_the_key():
    assert sessiondb.aad(key(1, "ou_a", "oc_g")) == "bot_session:1:oc_g:ou_a"
    assert sessiondb.aad(key(2, "ou_a")) == "bot_session:2::ou_a"


def test_seal_roundtrip_and_aad_binds_key():
    token = sessiondb.seal(MASTER, K, snap(summary="摘要", compacted=True))
    assert sessiondb.unseal(MASTER, K, token) == snap(summary="摘要", compacted=True)
    for other in (key(1, "ou_b"), key(2, "ou_a"), key(1, "ou_a", "oc_g")):     # 把密文挪到别人的位置：解不开
        with pytest.raises(ValueError):
            sessiondb.unseal(MASTER, other, token)
    with pytest.raises(secretbox.SecretBoxError):                                # SecretBoxError 是 ValueError 的子类
        sessiondb.unseal(secretbox.parse_key(secretbox.generate_key()), K, token)
    with pytest.raises(ValueError):
        sessiondb.unseal(MASTER, K, "v1:乱码")


@pytest.mark.parametrize("data", [
    "不是 JSON",
    "[]",
    json.dumps({"history": "x", "summary": "", "memos": [], "compacted": False}),
    json.dumps({"history": [{"role": "robot", "content": "x"}], "summary": "", "memos": [], "compacted": False}),
    json.dumps({"history": [{"role": "user"}], "summary": "", "memos": [], "compacted": False}),
    json.dumps({"history": [{"role": "tool", "tool": "t", "args": []}], "summary": "", "memos": [], "compacted": False}),
    json.dumps({"history": [], "summary": 1, "memos": [], "compacted": False}),
    json.dumps({"history": [], "summary": "", "memos": [{"question": "q"}], "compacted": False}),
    json.dumps({"history": [], "summary": "", "memos": [], "compacted": "是"}),
])
def test_a_payload_of_the_wrong_shape_is_a_value_error_that_does_not_echo_it(data):
    token = secretbox.seal(MASTER, data, aad=sessiondb.aad(K))                    # 钥匙与 aad 都对、形状不对
    with pytest.raises(ValueError) as info:
        sessiondb.unseal(MASTER, K, token)
    assert "SENTINEL" not in str(info.value) and "不是" not in str(info.value)


def test_a_snapshot_keeps_chinese_text_and_stays_out_of_repr():
    s = Snapshot(history("QSENTINEL问"), "SSENTINEL摘要", (Memo("QSENTINEL问", (), (), "om"),), False)
    assert "SENTINEL" not in repr(s) and "SENTINEL" not in repr(Save(K, s, 1.0, 0, 1)) and "SENTINEL" not in repr(Stored(K, s, 1.0, 0, 1))
    assert sessiondb.unseal(MASTER, K, sessiondb.seal(MASTER, K, s)) == s


def test_payload_has_no_plaintext(conn, tmp_path):
    (bot,) = bots(conn, tmp_path, {})
    assert sessiondb.write(conn, MASTER, save(key(bot, "ou_a"), question="暗号XYZ123"))

    def disk():
        return b"".join(p.read_bytes() for p in tmp_path.glob("index.db*"))          # 主文件加 WAL

    assert b"XYZ123" not in disk() and "暗号".encode() not in disk()
    conn.execute("CREATE TABLE _control (t TEXT)")
    conn.execute("INSERT INTO _control VALUES ('暗号XYZ123')")
    assert b"XYZ123" in disk(), "对照：明文真写进去的话，这样读得到"


def test_write_requires_keep_context_and_epoch(conn, tmp_path):
    off, on = bots(conn, tmp_path, {"keep_context": False}, {})
    conn.execute("UPDATE bot SET context_epoch = 3 WHERE id = ?", (on,))
    assert sessiondb.write(conn, MASTER, save(key(off, "ou_a"))) is False and rows(conn) == [], "没勾存库：不写"
    assert sessiondb.write(conn, MASTER, save(key(on, "ou_a"), epoch=2)) is False and rows(conn) == [], "epoch 对不上：不写"
    assert sessiondb.write(conn, MASTER, save(key(on + 50, "ou_a"))) is False and rows(conn) == [], "机器人已经不在了：不写，也不报外键错"
    assert sessiondb.write(conn, MASTER, save(key(on, "ou_a"), epoch=3, used_at=1234.5, version=7)) is True
    assert rows(conn) == [(on, "", "ou_a", 3, 1234.5, 7)]


def test_older_version_does_not_overwrite(conn, tmp_path):
    (bot,) = bots(conn, tmp_path, {"idle_minutes": IDLE_MAX})
    k = key(bot, "ou_a")
    assert sessiondb.write(conn, MASTER, Save(k, snap("第二版"), 1000.0, 0, 2)) is True
    assert sessiondb.write(conn, MASTER, Save(k, snap("第一版"), 1001.0, 0, 1)) is False, "旧的不盖新的"
    assert sessiondb.write(conn, MASTER, Save(k, snap("同一版"), 1002.0, 0, 2)) is False, "同一版也不盖"
    (stored,) = sessiondb.load_all(conn, MASTER, now=1100.0)
    assert stored.snapshot == snap("第二版") and (stored.version, stored.used_at) == (2, 1000.0)
    assert sessiondb.write(conn, MASTER, Save(k, snap("第三版"), 1003.0, 0, 3)) is True
    (stored,) = sessiondb.load_all(conn, MASTER, now=1100.0)
    assert stored.snapshot == snap("第三版") and (stored.version, stored.used_at) == (3, 1003.0)


def test_each_write_and_delete_is_its_own_short_statement(conn, tmp_path):
    (bot,) = bots(conn, tmp_path, {})
    sessiondb.write(conn, MASTER, save(key(bot, "ou_a")))
    assert not conn.in_transaction, "写完不留着事务（不占着写锁）"
    sessiondb.delete(conn, key(bot, "ou_a"))
    assert rows(conn) == [] and not conn.in_transaction
    sessiondb.delete(conn, key(bot, "ou_none"))                                    # 删不存在的：不报错
    plain = sqlite3.connect(tmp_path / "index.db", isolation_level=None)           # 没有 row_factory 的普通连接也行
    try:
        assert sessiondb.write(plain, MASTER, save(key(bot, "ou_b")))
        assert sessiondb.load_all(plain, MASTER, now=1100.0)[0].key == key(bot, "ou_b")
        assert sessiondb.sweep(plain, now=1100.0) == 0
    finally:
        plain.close()


def test_load_all_filters_and_deletes(conn, tmp_path):
    good, off, moved, old, broken = bots(conn, tmp_path, {}, {}, {}, {"idle_minutes": 5}, {})
    now = 100_000.0
    for bot, used_at in ((good, now - 60), (off, now - 60), (moved, now - 60), (old, now - 301), (broken, now - 60)):
        assert sessiondb.write(conn, MASTER, save(key(bot, "ou_a"), used_at=used_at))
    conn.execute("UPDATE bot SET keep_context = 0 WHERE id = ?", (off,))           # 写完之后取消存库（update_bot 会顺手删，这里只造这个状态）
    conn.execute("UPDATE bot SET context_epoch = 1 WHERE id = ?", (moved,))        # 写完之后改了角色
    conn.execute("UPDATE bot_session SET payload = ? WHERE bot_id = ?", (secretbox.seal(MASTER, "{}", aad="别处"), broken))
    loaded = sessiondb.load_all(conn, MASTER, now=now)
    assert [s.key for s in loaded] == [key(good, "ou_a")] and loaded[0].snapshot == snap()
    assert [r[0] for r in rows(conn)] == [good], "过期、epoch 不对、解不开、没勾存库的都删了"


def test_load_all_returns_what_it_stored(conn, tmp_path):
    (bot,) = bots(conn, tmp_path, {})
    group = key(bot, "ou_a", "oc_g")
    assert sessiondb.write(conn, MASTER, Save(group, snap("群里", summary="摘要", compacted=True), 1000.0, 0, 4))
    assert sessiondb.load_all(conn, MASTER, now=1100.0) == [Stored(group, snap("群里", summary="摘要", compacted=True), 1000.0, 0, 4)]


def test_load_all_keeps_most_recent_limit(conn, tmp_path):
    (bot,) = bots(conn, tmp_path, {"idle_minutes": IDLE_MAX})
    for i, who in enumerate(("ou_old", "ou_mid", "ou_new")):
        assert sessiondb.write(conn, MASTER, save(key(bot, who), question=who, used_at=100.0 * (i + 1)))
    loaded = sessiondb.load_all(conn, MASTER, now=400.0, limit=2)
    assert [s.key[2] for s in loaded] == ["ou_new", "ou_mid"]
    assert [r[2] for r in rows(conn)] == ["ou_mid", "ou_new"], "最旧的那行删了"


def test_a_broken_row_does_not_use_up_the_limit(conn, tmp_path):
    (bot,) = bots(conn, tmp_path, {"idle_minutes": IDLE_MAX})
    for i, who in enumerate(("ou_a", "ou_b", "ou_c")):
        sessiondb.write(conn, MASTER, save(key(bot, who), used_at=100.0 * (i + 1)))
    conn.execute("UPDATE bot_session SET payload = 'v1:坏' WHERE open_id = 'ou_c'")           # 最新的那条是坏的
    assert [s.key[2] for s in sessiondb.load_all(conn, MASTER, now=400.0, limit=2)] == ["ou_b", "ou_a"]


def test_load_all_without_master_returns_nothing_and_keeps_rows(conn, tmp_path):
    old, = bots(conn, tmp_path, {"idle_minutes": 5})
    sessiondb.write(conn, MASTER, save(key(old, "ou_a"), used_at=0.0))
    assert sessiondb.load_all(conn, None, now=10**9) == []
    assert len(rows(conn)) == 1, "没有主密钥：不读，连过期的也不删"


def test_undecryptable_rows_are_logged_by_type_name_only(conn, tmp_path, caplog):
    (bot,) = bots(conn, tmp_path, {})
    sessiondb.write(conn, MASTER, save(key(bot, "ou_a"), question="QSENTINEL问"))
    other = secretbox.parse_key(secretbox.generate_key())                           # 主密钥换了
    with caplog.at_level("DEBUG"):
        assert sessiondb.load_all(conn, other, now=1100.0) == []
    assert rows(conn) == []
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "SecretBoxError" in text and "QSENTINEL" not in text and "v1:" not in text


def test_sweep_uses_each_bots_idle(conn, tmp_path):
    short, long_ = bots(conn, tmp_path, {"idle_minutes": 5}, {"idle_minutes": 30})
    for bot in (short, long_):
        sessiondb.write(conn, MASTER, save(key(bot, "ou_a"), used_at=0.0))
    assert sessiondb.sweep(conn, now=300.0) == 0, "正好 5 分钟：还没过期"
    assert sessiondb.sweep(conn, now=600.0) == 1
    assert [r[0] for r in rows(conn)] == [long_]
    assert sessiondb.sweep(conn, now=1800.0) == 0 and sessiondb.sweep(conn, now=1801.0) == 1 and rows(conn) == []


def test_sweep_also_removes_rows_of_bots_that_stopped_keeping_or_moved_on(conn, tmp_path):
    off, moved, fine = bots(conn, tmp_path, {}, {}, {})
    for bot in (off, moved, fine):
        sessiondb.write(conn, MASTER, save(key(bot, "ou_a"), used_at=1000.0))
    conn.execute("UPDATE bot SET keep_context = 0 WHERE id = ?", (off,))
    conn.execute("UPDATE bot SET context_epoch = 1 WHERE id = ?", (moved,))
    assert sessiondb.sweep(conn, now=1001.0) == 2
    assert [r[0] for r in rows(conn)] == [fine]


def test_delete_then_write_replaces_a_row_that_has_a_higher_version(conn, tmp_path):
    """写库线程先进先出：新会话的 Drop 在前、v1 的 Save 在后，库里遗留的 v7 就不会把 v1 挡掉；版本规矩本身不变。"""
    (bot,) = bots(conn, tmp_path, {"idle_minutes": IDLE_MAX})
    k = key(bot, "ou_a")
    assert sessiondb.write(conn, MASTER, Save(k, snap("遗留的旧会话"), 1000.0, 0, 7))
    assert sessiondb.write(conn, MASTER, Save(k, snap("新会话"), 1001.0, 0, 1)) is False, "不先删：版本低的盖不过去"
    sessiondb.delete(conn, k)
    assert sessiondb.write(conn, MASTER, Save(k, snap("新会话"), 1001.0, 0, 1)) is True
    (stored,) = sessiondb.load_all(conn, MASTER, now=1100.0)
    assert stored.snapshot == snap("新会话") and (stored.version, stored.used_at) == (1, 1001.0)


def test_a_session_store_over_a_stale_high_version_row_writes_through(conn, tmp_path):
    """SessionStore 发的 Drop / Save 照队列顺序落库，遗留的高版本行挡不住新会话。"""
    (bot,) = bots(conn, tmp_path, {})
    k = key(bot, "ou_a")
    assert sessiondb.write(conn, MASTER, Save(k, snap("遗留的旧会话"), 1000.0, 0, 7))

    def apply(op):
        if isinstance(op, Drop):
            sessiondb.delete(conn, op.key)
        else:
            sessiondb.write(conn, MASTER, op)

    store = SessionStore(keep_of=lambda bot_id: (True, 0), sink=apply)
    store.commit(k, question="新问", answer="新答", pointers=[], memo=Memo("新问", (), (), "om_new"))
    store.commit(k, question="再问", answer="再答", pointers=[], memo=Memo("再问", (), (), "om_2"))
    (stored,) = sessiondb.load_all(conn, MASTER, now=time.time())
    assert stored.version == 2 and [h["content"] for h in stored.snapshot.history if h["role"] == "user"] == ["新问", "再问"]
