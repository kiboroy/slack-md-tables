"""slack-md-tables — Hermes Slack markdown 表格渲染插件。

* 自动拦截：Slack 适配器 ``SlackAdapter.send`` 被替换；
  当出站消息含 markdown 表格时，自动使用 Block Kit ``blocks`` 参数发送，
  利用 Slack Markdown block 的原生表格渲染能力。
  解析失败时回退原行为（text + mrkdwn），不破坏任何已有功能。
* 显式工具：注册 ``slack_send_table`` 工具，让 LLM 在需要时主动
  构建 Block Kit 消息并通过原有 send 通道发出去。

参考：
  * Slack Markdown block：支持 pipe-based 表格
    https://docs.slack.dev/reference/block-kit/blocks/markdown-block
  * Slack Table block：
    https://docs.slack.dev/reference/block-kit/blocks/table-block
  * Hermes plugin API：``hermes_cli/plugins.py::PluginContext``

使用：

.. code-block:: yaml

    # ~/.hermes/config.yaml
    plugins:
      enabled:
        - slack-md-tables

然后重启 gateway。无需配置环境变量——纯本地纯函数。
"""
from __future__ import annotations

import json
import logging

from .interceptor import install as install_interceptor

logger = logging.getLogger(__name__)


# --- slack_send_table 工具 ---

SEND_TABLE_SCHEMA = {
    "name": "slack_send_table",
    "description": (
        "Send a message with a rendered markdown table to the current Slack "
        "channel. Use this when you need to display a table in Slack — pass "
        "content as markdown with a GFM-style table (header + separator + "
        "data rows), and it will be rendered as a native Slack table via "
        "Block Kit. Surrounding text is preserved."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "content": {
                "type": "string",
                "description": (
                    "Markdown text containing a GFM table. The table will be "
                    "rendered natively in Slack. Surrounding text is preserved "
                    "as markdown blocks."
                ),
            },
        },
        "required": ["content"],
    },
}


async def _handle_slack_send_table(args: dict, **kwargs) -> str:
    """slack_send_table 工具实现。

    工具返回 Block Kit payload 给 LLM，实际发送由拦截器自动处理。
    """
    from .block_builder import build_blocks
    from .parser import split_into_blocks

    content = (args.get("content") or "").strip()
    if not content:
        return json.dumps({"success": False, "error": "content is required"})

    parsed_blocks = split_into_blocks(content)
    has_table = any(b.kind == "table" for b in parsed_blocks)
    slack_blocks = build_blocks(content, parsed_blocks)

    return json.dumps(
        {
            "success": True,
            "has_table": has_table,
            "block_count": len(slack_blocks),
            "blocks": slack_blocks,
            "note": (
                "The blocks will be auto-sent via Slack Block Kit when the "
                "model emits this content as its response. The Slack adapter "
                "interceptor handles the actual API call."
            ),
        },
        ensure_ascii=False,
    )


def register(ctx) -> None:
    """Hermes 插件注册入口。

    步骤：
      1. 注册 ``slack_send_table`` 工具
      2. 对 ``SlackAdapter.send`` 打 monkey-patch
    """
    # 1) 显式 send_table 工具
    ctx.register_tool(
        name="slack_send_table",
        toolset="slack",
        schema=SEND_TABLE_SCHEMA,
        handler=_handle_slack_send_table,
        is_async=True,
        description=SEND_TABLE_SCHEMA["description"],
        emoji="📊",
    )

    # 2) monkey-patch Slack platform
    ok = install_interceptor()
    if ok:
        logger.info("slack-md-tables plugin registered and interceptor installed")
    else:
        logger.info(
            "slack-md-tables plugin registered; interceptor will be applied "
            "lazily when slack module becomes importable (normal during CLI "
            "sessions without the gateway running)"
        )
