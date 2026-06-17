"""Slack Block Kit 构建器。

将解析后的 Block(text|table) 序列转换为 Slack Block Kit JSON。

Slack Markdown block 原生支持 pipe-based 表格，所以策略很简单：
* 文本段 → ``{"type": "markdown", "text": "..."}``
* 表格段 → 同样用 markdown block（Slack 会自动渲染表格）
* 如果单个 markdown block 超过 12,000 字符（Slack 的总限额），则拆分
* 超大表格（>12k chars）降级为 ``{"type": "table", ...}`` 原生 Table block

所有函数都是纯函数。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .parser import Block, MarkdownTable

logger = logging.getLogger(__name__)


# Slack Markdown block 累计字符上限
_SLACK_MD_CHAR_LIMIT = 12000
# 单个 block 安全阈值（留 500 字符余量给 JSON 转义开销）
_SLACK_MD_SAFE_LIMIT = 11500


@dataclass(frozen=True)
class BlockKitConfig:
    """Block Kit 构建配置。"""
    # 是否在表格过大时降级为原生 Table block（而非拆分 markdown）
    use_native_table_for_large: bool = True
    # 原生 Table block 最大行数（Slack 限制 100）
    native_table_max_rows: int = 100


def _md_block(text: str) -> Dict[str, Any]:
    """创建一个 Slack Markdown block。"""
    return {"type": "markdown", "text": text}


def _divider_block() -> Dict[str, Any]:
    """创建一个分割线 block。"""
    return {"type": "divider"}


def _native_table_block(
    table: MarkdownTable,
    max_rows: int = 100,
) -> Dict[str, Any]:
    """把 MarkdownTable 转成 Slack 原生 Table block。

    Table block 格式：
    {
        "type": "table",
        "rows": [
            [{"type": "raw_text", "text": "Header A"}, ...],
            [{"type": "raw_text", "text": "Data 1A"}, ...],
            ...
        ],
        "column_settings": [
            {"is_wrapped": true, "align": "left"},
            ...
        ]
    }
    """
    rows = []

    # Header row
    header_row = []
    for col in table.columns:
        header_row.append({"type": "raw_text", "text": col.name, "verbatim": False})
    rows.append(header_row)

    # Data rows
    for row in table.rows[:max_rows]:
        data_row = []
        for cell in row:
            data_row.append({"type": "raw_text", "text": cell, "verbatim": False})
        rows.append(data_row)

    # Column settings
    column_settings = []
    for col in table.columns:
        column_settings.append({
            "is_wrapped": True,
            "align": col.align if col.align in ("left", "center", "right") else "left",
        })

    return {
        "type": "table",
        "rows": rows,
        "column_settings": column_settings,
    }


def _table_to_markdown(table: MarkdownTable) -> str:
    """把 MarkdownTable 渲染回标准 markdown 表格文本。"""
    lines = []

    # Header
    header = "| " + " | ".join(col.name for col in table.columns) + " |"
    lines.append(header)

    # Separator
    sep_parts = []
    for col in table.columns:
        if col.align == "center":
            sep_parts.append(":---:")
        elif col.align == "right":
            sep_parts.append("---:")
        else:
            sep_parts.append("---")
    sep = "| " + " | ".join(sep_parts) + " |"
    lines.append(sep)

    # Data rows
    for row in table.rows:
        row_line = "| " + " | ".join(row) + " |"
        lines.append(row_line)

    return "\n".join(lines)


def build_blocks(
    content: str,
    parsed_blocks: List[Block],
    cfg: Optional[BlockKitConfig] = None,
) -> List[Dict[str, Any]]:
    """把解析后的 Block 列表转为 Slack Block Kit blocks 数组。

    策略：
    1. 把连续的 text + table 合并成 markdown blocks
    2. 如果单个 markdown block 超过字符限制，拆分成多个
    3. 超大表格降级为原生 Table block
    """
    cfg = cfg or BlockKitConfig()
    slack_blocks: List[Dict[str, Any]] = []
    md_buffer: List[str] = []

    def flush_md() -> None:
        """把 md_buffer 里的内容拼成一个或多个 markdown block。"""
        if not md_buffer:
            return
        text = "\n".join(md_buffer)
        md_buffer.clear()

        if len(text) <= _SLACK_MD_SAFE_LIMIT:
            slack_blocks.append(_md_block(text))
        else:
            # 需要拆分：按段落拆，每个段落不超过限制
            paragraphs = text.split("\n\n")
            chunk = ""
            for para in paragraphs:
                if len(chunk) + len(para) + 2 > _SLACK_MD_SAFE_LIMIT:
                    if chunk:
                        slack_blocks.append(_md_block(chunk))
                    # 如果单个段落就超限，强制按字符切
                    if len(para) > _SLACK_MD_SAFE_LIMIT:
                        for i in range(0, len(para), _SLACK_MD_SAFE_LIMIT):
                            slack_blocks.append(_md_block(para[i:i + _SLACK_MD_SAFE_LIMIT]))
                        chunk = ""
                    else:
                        chunk = para
                else:
                    chunk = chunk + "\n\n" + para if chunk else para
            if chunk:
                slack_blocks.append(_md_block(chunk))

    for block in parsed_blocks:
        if block.kind == "text":
            if block.text.strip():
                md_buffer.append(block.text)
        elif block.kind == "table" and block.table is not None:
            table_md = _table_to_markdown(block.table)
            table_char_count = len(table_md)

            if table_char_count > _SLACK_MD_SAFE_LIMIT and cfg.use_native_table_for_large:
                # 超大表格：先 flush 文本，然后用原生 Table block
                flush_md()
                slack_blocks.append(_native_table_block(block.table, cfg.native_table_max_rows))
            else:
                # 正常表格：作为 markdown 文本加入 buffer
                md_buffer.append(table_md)

    flush_md()
    return slack_blocks


def build_message_payload(
    content: str,
    parsed_blocks: List[Block],
    cfg: Optional[BlockKitConfig] = None,
) -> Optional[str]:
    """构建完整的 Slack chat.postMessage blocks payload。

    返回 JSON 字符串，如果消息不含表格则返回 None（让原方法处理）。
    """
    has_table = any(b.kind == "table" for b in parsed_blocks)
    if not has_table:
        return None

    slack_blocks = build_blocks(content, parsed_blocks, cfg)
    if not slack_blocks:
        return None

    return json.dumps(slack_blocks, ensure_ascii=False)
