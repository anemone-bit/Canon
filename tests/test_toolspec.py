"""工具清单：一份定义，两个消费者。

这里盯的是「定义不分叉」。**「站内 agent 只拿 8 个」那条穷举不在这里**——
它是权限断言，跟角色 × zone 矩阵放在一起（`test_permission_matrix.py`）。
"""

from __future__ import annotations

import pytest

from canon.agent import tools, toolspec


def test_surfaces_covers_exactly_the_tools_that_exist():
    """新加一个工具却忘了给它定面，这里就红。

    反向也一样：SURFACES 里留着一个已经删掉的名字，同样红。
    """
    assert set(toolspec.SURFACES) == set(tools.TOOL_NAMES)
    assert set(toolspec.BY_NAME) == set(tools.TOOL_NAMES)


def test_every_tool_has_a_description_the_model_can_act_on():
    for spec in toolspec.SPECS:
        assert spec.description, f"{spec.name} 没有 docstring——模型看不到它是干什么的"
        assert spec.parameters.get("type") == "object"


def test_schema_is_plain_json_schema_not_pydantic_leftovers():
    """兼容端点对 anyOf 的支持参差，可选参数必须被压平（`_normalize`）。"""
    for spec in toolspec.SPECS:
        assert "title" not in spec.parameters
        for prop_name, prop in spec.parameters.get("properties", {}).items():
            assert "title" not in prop, f"{spec.name}.{prop_name} 还带着 pydantic 的 title"
            assert "anyOf" not in prop, f"{spec.name}.{prop_name} 的可选类型没压平"
            assert "type" in prop, f"{spec.name}.{prop_name} 没有 type"


def test_required_comes_from_the_signature():
    search = toolspec.BY_NAME["search_kb"]
    assert search.parameters["required"] == ["query"]
    assert search.parameters["properties"]["limit"]["type"] == "integer"
    assert search.parameters["properties"]["service"]["type"] == "string"

    doc = toolspec.BY_NAME["get_doc"]
    assert doc.parameters["required"] == ["basename"]

    # 无参工具不该长出参数来
    assert toolspec.BY_NAME["list_services"].parameters["properties"] == {}


def test_both_wire_shapes_carry_the_same_schema():
    spec = toolspec.BY_NAME["get_doc"]
    assert spec.as_openai()["function"]["parameters"] == spec.parameters
    assert spec.as_anthropic()["input_schema"] == spec.parameters
    assert spec.as_openai()["function"]["name"] == "get_doc"
    assert spec.as_anthropic()["name"] == "get_doc"


def test_wrappers_are_signature_carriers_not_an_execution_path():
    """包装函数只用来派生 schema。真跑起来必须炸，免得有人拿它绕过 tools.call。"""
    wrappers = toolspec.build_wrappers(toolspec._never_runs)
    with pytest.raises(RuntimeError):
        wrappers["get_index"]()


def test_mcp_server_registers_all_nine_from_the_same_list():
    """当前 mcp 面九个工具都开，且注册的名字来自同一份清单（``toolspec.names("mcp")``）。"""
    from canon.agent.mcp_server import build_server

    server = build_server()
    registered = {t.name for t in server._tool_manager.list_tools()}
    assert registered == set(toolspec.names(toolspec.MCP))


def test_mcp_descriptions_match_the_shared_definition():
    """两个消费者拿到的工具描述必须是同一份，不能这边改了那边没跟上。"""
    from canon.agent.mcp_server import build_server

    for tool in build_server()._tool_manager.list_tools():
        assert (tool.description or "").strip() == toolspec.BY_NAME[tool.name].description
