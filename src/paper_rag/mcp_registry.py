"""Check the actual tool contract before SDK coercion or access to any library."""

from difflib import get_close_matches

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

_WRITES = frozenset({"save_research_entry", "sync_knowledge_base", "add_kb_gap", "update_kb_gap"})


def recovery(message):
    """Bounded, non-executing hints. Never echo an argument, path or quote."""
    if "同号" in message:
        return dict(
            code="ambiguous_id",
            choose=["original", "confirmed"],
            action="先确认要读原件还是校对稿，明确填写 edition。也可从原检索结果沿用路径与版本。",
        )
    if "没有校对稿" in message or "没有确认稿" in message:
        return dict(code="wrong_edition", action="请确认需要的资料库和稿本。理论库只提供原件。")
    if "授权" in message or "越界" in message:
        return dict(code="check_access", action="请在工作台核对当前授权。未切换范围，也未自动重发。")
    if "项目" in message and any(
        x in message for x in ("指定", "传入", "请选择", "未找到", "明确", "核对项目名称")
    ):
        return dict(
            code="choose_project",
            action="先核对项目，再把选中的项目名称填入 project。",
            example=dict(tool="list_primary_projects", arguments={}),
        )
    if any(s in message for s in ("第一页", "游标", "从头逐", "重新获取第一页")):
        return dict(code="restart_page", action="保留项目、筛选和稿本，去掉 cursor 从首屏重查。")
    if any(
        s in message for s in ("过期", "已撤回", "重新检索", "资料或版本", "旧校验", "revision", "layout")
    ):
        return dict(
            code="check_version", action="请在原授权范围重新检索，核对同一来源后使用新的 revision 和 layout。"
        )
    if any(s in message for s in ("max_bytes", "max_chars", "预算", "字节上限", "返回上限")):
        field = "max_chars" if "max_chars" in message else "max_bytes"
        return dict(
            code="adjust_budget",
            parameter=field,
            action=f"保留原筛选，核对 {field}。单条放不下时可增至 60000，仍超出请缩小范围。",
        )
    return {}


def problem(message):
    data = dict(ok=False, error=message)
    hint = recovery(message)
    if hint:
        data["recovery"] = hint
    return data


class KnowledgeServer(MCPServer):
    async def call_tool(self, name, arguments, context=None):
        # Default SDK models discard extra fields. Dropping a misspelled
        # project, speaker or edition can turn a narrow query into a wide one.
        tool = self._tool_manager.get_tool(name)
        if tool is None and name in _WRITES:
            raise ToolError("当前连接没有开放这项写入。未写入、未重试。请在工作台核对授权。")
        if tool is not None and arguments:
            fields = tool.parameters.get("properties", {})
            if not isinstance(arguments, dict):
                raise ToolError("请按工具说明提供一组有名称的参数。未执行本次操作。")
            # Pre-v1.1 gap clients still submit this retired display-only
            # field. Never apply it or advertise it in the current schema.
            if name in {"add_kb_gap", "update_kb_gap"} and "priority" in arguments:
                arguments = {k: v for k, v in arguments.items() if k != "priority"}
            unknown = set(arguments) - fields.keys()
            if unknown:
                if name == "kb_status":
                    raise ToolError("状态查询的参数不正确。仅检查连接请单独传 connection_only=true。")
                # Suggest parameter names from this registered tool only.
                names = []
                for key in list(unknown)[:6]:
                    if isinstance(key, str):
                        names.extend(get_close_matches(key[:80], fields, n=1, cutoff=0.64))
                tip = "请核对 " + "、".join(sorted(set(names))) if names else "请按当前工具说明核对参数名称"
                if "topic" in unknown and "sub_kb" in fields:
                    tip = "一手子库用 sub_kb。需要理论文献时请先确认库和授权"
                elif "sub_kb" in unknown and "topic" in fields:
                    tip = "理论子库用 topic。需要一手材料时请先确认库、项目和授权"
                raise ToolError("有未识别的参数，未执行本次操作。" + tip + "。")
        return await super().call_tool(name, arguments, context)
