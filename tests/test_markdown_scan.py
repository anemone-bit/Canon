import time

from canon.parse.markdown_scan import (
    Section,
    extract_relative_links,
    extract_title,
    extract_wiki_links,
    split_sections,
    strip_code,
)


def test_strip_code_removes_fences_but_keeps_line_count():
    text = "a\n```py\nprint(1)\n```\nb\n"
    out = strip_code(text)
    assert out.split("\n") == ["a", "", "", "", "b", ""]


def test_strip_code_removes_inline_spans():
    assert strip_code("见 `[[crm-xxx]]` 写法").strip() == "见  写法"


def test_strip_code_handles_tilde_fences_and_long_backticks():
    text = "a\n~~~\nx\n~~~\nb\n````\ny\n````\nc\n"
    out = strip_code(text).split("\n")
    assert out[0] == "a" and out[4] == "b" and out[8] == "c"
    assert "x" not in out and "y" not in out


def test_extract_wiki_links_covers_all_three_forms():
    body = "\n".join(
        [
            "见 [[crm-库表结构]]。",
            "带别名 [[crm-业务与数据流转|业务流转]]。",
            "带路径 [[program/pages/ca-客户端界面地图-页面功能与接口对照]]。",
            "带小节 [[crm-库表结构#三、核心表|核心表]]。",
            "本页锚点 [[#五、判定规则]]。",
            "嵌入 ![[attachments/x.png]]。",
            "示例 `[[不算链接]]`。",
            "```",
            "[[围栏里也不算]]",
            "```",
        ]
    )
    links = extract_wiki_links(body)
    assert [(link.target, link.form, link.line) for link in links] == [
        ("crm-库表结构", "bare", 0),
        ("crm-业务与数据流转", "bare", 1),
        ("program/pages/ca-客户端界面地图-页面功能与接口对照", "path", 2),
        ("crm-库表结构", "bare", 3),
        ("", "anchor", 4),
        ("attachments/x.png", "path", 5),
    ]
    assert links[1].alias == "业务流转"
    assert links[3].section == "三、核心表"
    assert links[4].section == "五、判定规则"
    assert links[5].embed is True
    assert links[0].embed is False


def test_extract_wiki_links_strips_md_suffix_from_target():
    (link,) = extract_wiki_links("[[crm-库表结构.md]]")
    assert link.target == "crm-库表结构"
    assert link.raw == "crm-库表结构.md"


def test_extract_wiki_links_unescapes_obsidian_pipe_escape():
    (link,) = extract_wiki_links(r"[[#OfflineRule 到底谁在用\|「谁在用」]]")
    assert link.form == "anchor"
    assert link.section == "OfflineRule 到底谁在用"
    assert link.alias == "「谁在用」"


def test_extract_title_prefers_frontmatter_then_h1_then_basename():
    assert extract_title({"title": "标题 A"}, "# 标题 B\n", "bn") == "标题 A"
    assert extract_title({}, "> 引用\n\n# 标题 B\n\n正文", "bn") == "标题 B"
    assert extract_title({}, "没有标题\n", "bn") == "bn"
    assert extract_title({"title": "  "}, "# 标题 B\n", "bn") == "标题 B"


def test_extract_title_ignores_h1_inside_a_code_fence():
    assert extract_title({}, "```\n# 不是标题\n```\n# 真标题\n", "bn") == "真标题"


def test_split_sections_returns_heading_ranges_covering_the_body():
    body = "\n".join(
        [
            "前言",  # 0
            "# 一级",  # 1
            "内容 A",  # 2
            "## 二级",  # 3
            "内容 B",  # 4
            "# 另一个一级",  # 5
            "内容 C",  # 6
        ]
    )
    secs = split_sections(body)
    assert [(s.heading, s.level, s.start_line, s.end_line) for s in secs] == [
        ("", 0, 0, 0),
        ("一级", 1, 1, 2),
        ("二级", 2, 3, 4),
        ("另一个一级", 1, 5, 6),
    ]
    assert secs[2].text == "## 二级\n内容 B"


def test_split_sections_ignores_headings_inside_fences():
    body = "# 真\n```\n# 假\n```\n尾\n"
    assert [s.heading for s in split_sections(body)] == ["真"]


def test_split_sections_omits_the_preamble_when_the_doc_opens_with_a_heading():
    assert [s.heading for s in split_sections("# 甲\nx\n## 乙\ny\n")] == ["甲", "乙"]


def test_split_sections_on_empty_body():
    assert split_sections("") == [
        Section(heading="", level=0, start_line=0, end_line=0, text="")
    ]


def test_strip_code_handles_double_backtick_spans():
    # 规则文档里写示例链接用的是双反引号，里面的 [[..]] 不算链接
    assert strip_code("裸名链接（``[[crm-xxx]]``）按名解析").strip() == "裸名链接（）按名解析"
    assert extract_wiki_links("见 ``[[示例]]`` 与 [[crm-库表结构]]")[0].target == "crm-库表结构"
    assert len(extract_wiki_links("见 ``[[示例]]``")) == 0


def test_a_longer_fence_can_show_a_shorter_one():
    """四个反引号包住一段带代码块的示例：里面的 ``` 是内容，不是结尾。"""
    body = "\n".join([
        "# 写文档的规矩",
        "````md",
        "```bash",
        "# 安装依赖",
        "```",
        "[[示例里的不算]]",
        "````",
        "## 下一节",
        "[[真链接]]",
    ])
    assert [s.heading for s in split_sections(body)] == ["写文档的规矩", "下一节"]
    assert [link.target for link in extract_wiki_links(body)] == ["真链接"]


def test_a_fence_closes_only_on_a_bare_marker_of_the_same_kind():
    """结束行只有围栏符号本身（可以更长、可以有尾随空白）；带语言名的、换了符号的都是内容。"""
    body = "```\n```python\n# 一\n~~~\n# 二\n`````  \n# 三"
    assert [s.heading for s in split_sections(body)] == ["", "三"]


def test_a_line_starting_with_an_inline_triple_backtick_span_is_not_a_fence():
    """整段代码写在一行里的 ```x``` 是行内代码，后面的标题照常算。"""
    body = "```npm ci``` 装依赖\n# 甲\n[[乙]]"
    assert [s.heading for s in split_sections(body)] == ["", "甲"]
    assert [link.target for link in extract_wiki_links(body)] == ["乙"]


def test_an_unmatched_backtick_run_does_not_hide_the_links_after_it():
    """行内代码两头的反引号个数要一样：多出来的反引号是普通字符。"""
    assert [link.target for link in extract_wiki_links("``` 见 [[甲]] 与 ``[[乙]]``")] == ["甲"]


def test_relative_links_keep_every_way_of_writing_them():
    line = "[![徽章](a.png)](a.md) [当心!](b.md) [a!b](c.md) ![图!](d.png) [x [y] ![z]](e.md) ![](f.png)"
    assert [(link.target, link.embed) for link in extract_relative_links(line, "x.md")] == [
        ("a.md", False), ("a.png", True), ("b.md", False), ("c.md", False),
        ("d.png", True), ("e.md", False), ("f.png", True),
    ]


def test_hostile_lines_are_scanned_in_reasonable_time():
    """一行写成什么样都不能卡住：建索引、写入闸门、改名改写链接都要扫正文。"""
    lines = [
        "[a](b.md) [" + "![x]" * 2000,       # 没闭合的方括号后面一串图片：每个 ! 两种吃法就是 2 的 n 次方
        "`" * 20_000 + "x" * 20_000,          # 没配对的一长串反引号
        "# 标题" + " " * 20_000 + "x",        # 标题中间一大片空格
        "\\[" * 40_000,                       # 一长串转义的方括号：每个都当成定义的开头去试就是平方级
    ]
    started = time.monotonic()
    for line in lines:
        extract_wiki_links(line)
        extract_relative_links(line, "x.md")
        split_sections(line)
        extract_title({}, line, "x")
    assert time.monotonic() - started < 5
