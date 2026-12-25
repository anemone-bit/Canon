"""分词规则：什么算一个词。索引侧与查询侧是同一个函数，这里按「写进库里的能不能搜出来」验。"""

from __future__ import annotations

import unicodedata

import pytest
from synonym_helpers import LEXICON_PATH, doc, lexicon_doc, make_kb, reindex

from canon.parse.synonyms import parse_synonym_doc, term_tokens
from canon.parse.tokenizer import query_tokens, tokenize
from canon.query.search import Fts5SearchBackend


@pytest.mark.parametrize("text, tokens", [
    ("git commit --amend", ["git", "commit", "amend"]),
    ("__init__.py", ["init", "py"]),
    ("FOO__BAR", ["FOO", "BAR"]),
    ("## -- __ ... +", []),
    ("C++ 和 C#", ["C++", "和", "C#"]),
    ("超时 50%", ["超时", "50%"])])
def test_a_token_needs_a_letter_or_digit(text, tokens):
    """纯符号进了索引会被 FTS5 丢掉，当成检索词就永远打空。"""
    assert query_tokens(text) == tokens


@pytest.mark.parametrize("text, tokens", [
    ("Обновление сервера", ["Обновление", "сервера"]),
    ("Größe naïve", ["Größe", "naïve"]),
    ("데이터베이스 설정", ["데이터베이스", "설정"]),
    ("このエラーを直す", ["この", "エラー", "を", "直", "す"]),
    ("ข้อผิดพลาด", ["ข้อผิดพลาด"]),
    ("部署Größe说明", ["部署", "Größe", "说明"])])
def test_other_scripts_are_kept_as_whole_words(text, tokens):
    """片假名、平假名各算一段：片假名多是名词，夹在句子里也要搜得到。"""
    assert query_tokens(text) == tokens


@pytest.mark.parametrize("text, word", [
    ("Dockerコンテナ", "Docker"), ("Docker를 설치", "Docker"), ("PDFы", "PDF"), ("接口エラー", "接口")])
def test_ascii_and_han_words_glued_to_another_script_stay_searchable(text, word):
    assert word in query_tokens(text)


def test_a_long_unbroken_ascii_run_is_tokenized_quickly():
    """内嵌的 base64 一行几十万字符：找别的文字不能从每个位置重扫一遍。"""
    assert query_tokens("a" * 300_000 + " é") == ["a" * 300_000, "é"]


KB = {
    "git.md": doc("提交", "改最后一次提交用 `git commit --amend`，包入口是 `__init__.py`。"),
    "ja.md": doc("日文", "このエラーを直す。"),
    "ru.md": doc("俄文", "Обновление сервера каждую ночь."),
    "de.md": doc("德文", "Die Größe der Datei."),
    "plain.md": doc("别的", "与上面几篇无关。"),
}


@pytest.mark.parametrize("query, basename", [
    ("git commit --amend", "git"), ("__init__.py", "git"),
    ("エラー", "ja"), ("Обновление", "ru"), ("обновление", "ru"), ("Größe", "de"),
    (unicodedata.normalize("NFD", "Größe"), "de")])
def test_text_copied_from_a_document_is_an_exact_hit(conn, tmp_path, query, basename):
    reindex(conn, make_kb(tmp_path, KB))
    out = Fts5SearchBackend(conn).search(query)
    assert [h.basename for h in out.hits] == [basename]
    assert (out.match, out.dropped) == ("all", ())


def test_synonyms_accept_the_same_words_as_the_tokenizer(conn, tmp_path):
    """词表与检索对「什么算词」说法一致：别的文字能写进词表，查询里没认出的词也不能悄悄少一个。"""
    assert term_tokens("Größe エラー") == ("größe", "エラー")
    parsed = parse_synonym_doc(lexicon_doc("| 报错、エラー | | |"))
    assert [t.text for t in parsed.groups[0].equivalents] == ["报错", "エラー"] and parsed.issues == ()

    reindex(conn, make_kb(tmp_path, {**KB, LEXICON_PATH: lexicon_doc("| 报错、エラー | | |")}))
    backend = Fts5SearchBackend(conn)
    assert "ja" in [h.basename for h in backend.search("报错").hits]
    assert backend.search("报错 Обновление").dropped  # 没有哪篇两个词都有：必须如实说出去掉了哪个


def test_index_text_and_query_split_the_same_way():
    text = "このエラーを Größe 直す, git commit --amend 部署 50%"
    assert tokenize(text).split(" ") == query_tokens(text)
