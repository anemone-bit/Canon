from canon.parse.markdown_scan import (
    Section,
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
