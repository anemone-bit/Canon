from canon.identity.access import viewer_for
from canon.parse.render import (
    DbResolver,
    NullResolver,
    render_document,
    render_markdown,
)

ADMIN = viewer_for(None, ["admin"])
PRODUCT = viewer_for(None, ["product"])


def _r(conn):
    return DbResolver(conn, ADMIN)


def test_bare_wikilink_becomes_a_link(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("见 [[crm-库表结构]]。", _r(conn))
    assert '<a class="wikilink" href="/doc/crm-库表结构">crm-库表结构</a>' in out


def test_alias_is_used_as_the_label(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("[[crm-库表结构|表结构]]", _r(conn))
    assert ">表结构</a>" in out
    assert "/doc/crm-库表结构" in out


def test_section_link_appends_an_anchor(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("[[crm-业务与数据流转#待确认]]", _r(conn))
    assert 'href="/doc/crm-业务与数据流转#待确认"' in out
    assert "§ 待确认" in out


def test_path_form_resolves_to_the_document(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("[[program/pages/crm-管理端界面地图]]", _r(conn))
    assert 'href="/doc/crm-管理端界面地图"' in out


def test_broken_link_is_red_and_not_clickable(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("看 [[根本没有这篇]]", _r(conn))
    assert 'class="link-broken"' in out
    assert "[[根本没有这篇]]" in out
    assert "<a " not in out, "断链绝不能渲染成可点的 <a>"


def test_invisible_target_is_neutral_and_not_a_leak(indexed_mini):
    """product 看不到 program/databases：链接不可点、不标红（不是文档坏了），
    也不区分「没权限」与「不存在」——不泄露存在性。"""
    conn, _ = indexed_mini
    out = render_markdown("[[crm-库表结构]]", DbResolver(conn, PRODUCT))
    assert 'class="link-restricted"' in out
    assert "link-broken" not in out
    assert "/doc/" not in out
    assert "<a " not in out
    ghost = render_markdown("[[根本没有这篇]]", DbResolver(conn, PRODUCT))
    assert 'class="link-restricted"' in ghost, "受限角色看不出目标是没权限还是不存在"


def test_unrestricted_viewer_still_sees_real_broken_links_in_red(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("[[根本没有这篇]]", DbResolver(conn, ADMIN))
    assert 'class="link-broken"' in out
    assert "link-restricted" not in out


def test_anchor_link_points_within_the_page(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("回到 [[#待确认]]", _r(conn))
    assert 'class="anchor" href="#待确认"' in out


def test_attachment_embed_becomes_an_img(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("![[attachments/x.png]]", _r(conn))
    assert '<img class="embed" src="/asset/attachments/x.png"' in out


def test_extensionless_attachment_embed_also_resolves(indexed_mini):
    conn, _ = indexed_mini
    assert 'src="/asset/attachments/x.png"' in render_markdown("![[x]]", _r(conn))


def test_document_embed_renders_as_a_link_not_a_recursive_inline(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("![[crm-库表结构]]", _r(conn))
    assert 'href="/doc/crm-库表结构"' in out
    assert "<img" not in out


def test_wikilinks_inside_code_are_left_alone(indexed_mini):
    conn, _ = indexed_mini
    inline = render_markdown("写法 `[[crm-库表结构]]`", _r(conn))
    assert "<code>[[crm-库表结构]]</code>" in inline
    assert "wikilink" not in inline

    fenced = render_markdown("```\n[[crm-库表结构]]\n```", _r(conn))
    assert "wikilink" not in fenced
    assert "link-broken" not in fenced


def test_mermaid_fence_is_handed_to_the_client(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("```mermaid\ngraph TD;\n A-->B;\n```", _r(conn))
    assert '<pre class="mermaid">' in out
    assert "graph TD;" in out


def test_other_fences_stay_code_blocks(indexed_mini):
    conn, _ = indexed_mini
    out = render_markdown("```python\nprint(1)\n```", _r(conn))
    assert "<pre" in out and 'class="mermaid"' not in out


def test_html_in_the_body_is_escaped():
    out = render_markdown("<script>alert(1)</script>", NullResolver())
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


def test_headings_get_anchors():
    out = render_markdown("## 三、核心表")
    assert '<h2 id="三核心表">' in out, "CJK 标点不进锚点，中文字符保留"


def test_section_link_anchor_matches_the_heading_anchor(indexed_mini):
    """指向小节的链接必须落在该小节标题真实的 id 上，否则跳转是空的。"""
    conn, _ = indexed_mini
    heading = render_markdown("## 三、核心表")
    link = render_markdown("[[crm-库表结构#三、核心表]]", _r(conn))
    anchor = heading.split('id="', 1)[1].split('"', 1)[0]
    assert f'href="/doc/crm-库表结构#{anchor}"' in link


def test_render_document_greys_out_the_unverified_section(indexed_mini):
    conn, _ = indexed_mini
    body = "# 标题\n\n正文\n\n## 待确认\n\n- 一条未核实断言\n"
    out = render_document(body, _r(conn))
    assert '<section class="unverified">' in out
    assert "未核实断言，不可作事实引用" in out
    assert "一条未核实断言" in out
    # 正常小节不该被包进去
    head, _, tail = out.partition('<section class="unverified">')
    assert "正文" in head
    assert "正文" not in tail


def test_render_document_leaves_normal_documents_alone(indexed_mini):
    conn, _ = indexed_mini
    out = render_document("# 标题\n\n正文\n", _r(conn))
    assert "unverified" not in out
    assert "正文" in out


def test_render_document_renders_the_whole_mini_kb_doc(indexed_mini):
    conn, _ = indexed_mini
    from canon.query.docs import get_doc

    doc = get_doc(conn, viewer=ADMIN, basename="crm-业务与数据流转")
    assert doc is not None
    out = render_document(doc.body, _r(conn))
    assert 'class="wikilink"' in out
    assert 'class="link-broken"' in out
    assert 'class="unverified"' in out
    assert "内联里的不算" not in out.replace("<code>[[内联里的不算]]</code>", "")
    assert "wikilink" in out


def test_reference_links_find_definitions_in_another_section(indexed_mini):
    """定义通常集中写在文末，用它的地方在前面的小节里——包括标灰的「待确认」。"""
    conn, _ = indexed_mini
    body = (
        "# 标题\n\n参见 [接口规范][api]、[部署]、[表][tab] 与 [没定义][nope]。\n\n"
        "## 待确认\n\n![图][pic]\n\n"
        "## 参考\n\n[api]: https://example.com/api \"规范\"\n[部署]: https://example.com/deploy\n"
        "[tab]: /program/databases/crm-库表结构.md\n[pic]: https://example.com/a.png\n[api]: https://example.com/again\n"
    )
    out = render_document(body, _r(conn))
    assert '<a href="https://example.com/api" title="规范">接口规范</a>' in out
    assert '<a href="https://example.com/deploy">部署</a>' in out
    assert ">表</a>" in out and "/doc/crm-" in out
    assert '<img src="https://example.com/a.png" alt="图"' in out
    assert "[没定义][nope]" in out, "没有定义的照旧是普通文字"
    assert "again" not in out, "同名定义以先出现的为准"


def test_reference_definitions_inside_a_code_fence_do_not_count():
    out = render_document("见 [甲][a]\n\n## 示例\n\n```\n[a]: https://example.com\n```\n")
    assert "[甲][a]" in out and "<a " not in out


def test_a_nested_fence_is_rendered_as_one_code_block():
    out = render_document("# 甲\n\n````md\n```bash\n# 安装依赖\n```\n````\n\n## 乙\n")
    assert out.count("<pre>") == 1 and "<h1 id=\"安装依赖\">" not in out
    assert "```bash\n# 安装依赖\n```" in out
