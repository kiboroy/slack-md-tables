"""Markdown 表格解析器 — Slack 版。

与 feishu-md-tables 插件共享相同的 GFM 表格解析逻辑，但输出结构
针对 Slack Block Kit 做了调整。

所有函数都是纯函数，不依赖 Hermes。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple


# ---------------------------------------------------------------------------
# Public data classes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TableColumn:
    """单列表头定义。"""
    name: str           # 表头原始文本
    align: str = "left"  # "left" | "center" | "right"


@dataclass(frozen=True)
class MarkdownTable:
    """一个 markdown 表格的解析结果。"""
    columns: Tuple[TableColumn, ...]
    rows: Tuple[Tuple[str, ...], ...]  # 每行 = 一组 cell 文本
    raw: str                            # 原始 markdown 表格文本


@dataclass
class Block:
    """消息中的一个 block：要么是纯文本，要么是一个表格。"""
    kind: str  # "text" | "table"
    text: str = ""
    table: Optional[MarkdownTable] = None


# ---------------------------------------------------------------------------
# Regex
# ---------------------------------------------------------------------------

_TABLE_HEADER_RE = re.compile(r"^\s*\|(.+)\|\s*$")
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|(\s*:?-{2,}:?\s*\|)+\s*$")
_ALIGN_RE = re.compile(r"^\s*:?(-{2,}):?\s*$")
_CELL_TRIM_RE = re.compile(r"^\s+|\s+$")
_QUICK_TABLE_HINT_RE = re.compile(r"^\|.*\|\s*\n\s*\|[-:| ]+\|", re.MULTILINE)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _split_row(line: str) -> List[str]:
    """把一行 ``| a | b | c |`` 切成 ``[a, b, c]``。"""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    PLACEHOLDER = "\x00PIPE\x00"
    parts = stripped.replace("\\|", PLACEHOLDER).split("|")
    return [
        _CELL_TRIM_RE.sub("", p).replace(PLACEHOLDER, "|")
        for p in parts
    ]


def _parse_align(token: str) -> str:
    m = _ALIGN_RE.match(token)
    if not m:
        return "left"
    t = token.strip()
    if t.startswith(":") and t.endswith(":"):
        return "center"
    if t.endswith(":"):
        return "right"
    return "left"


# ---------------------------------------------------------------------------
# Single-table parser
# ---------------------------------------------------------------------------


def parse_markdown_table(block: str) -> Optional[MarkdownTable]:
    """解析一个单独的 markdown 表格块。返回 None 表示不是合法表格。"""
    if not block or not block.strip():
        return None

    lines = block.strip("\n").splitlines()
    if len(lines) < 2:
        return None
    if not _TABLE_HEADER_RE.match(lines[0]):
        return None
    if not _TABLE_SEPARATOR_RE.match(lines[1]):
        return None

    header_cells = _split_row(lines[0])
    sep_cells = _split_row(lines[1])

    columns: List[TableColumn] = []
    for hcell, scell in zip(header_cells, sep_cells):
        columns.append(TableColumn(
            name=hcell.strip(),
            align=_parse_align(scell),
        ))

    rows: List[Tuple[str, ...]] = []
    n_cols = len(columns)
    for raw in lines[2:]:
        if not raw.strip():
            continue
        if not raw.lstrip().startswith("|"):
            continue
        cells = _split_row(raw)
        if len(cells) < n_cols:
            cells = cells + [""] * (n_cols - len(cells))
        elif len(cells) > n_cols:
            cells = cells[:n_cols]
        rows.append(tuple(cells))

    return MarkdownTable(
        columns=tuple(columns),
        rows=tuple(rows),
        raw=block,
    )


# ---------------------------------------------------------------------------
# Block splitter
# ---------------------------------------------------------------------------


def _is_separator_line(line: str) -> bool:
    return bool(_TABLE_SEPARATOR_RE.match(line))


def _is_table_header_line(line: str) -> bool:
    return bool(_TABLE_HEADER_RE.match(line))


def split_into_blocks(content: str) -> List[Block]:
    """把消息内容切成 Block 列表（text | table），保序。"""
    if not content:
        return []

    lines = content.splitlines()
    blocks: List[Block] = []
    text_buffer: List[str] = []
    i = 0
    n = len(lines)

    def flush_text() -> None:
        if text_buffer:
            blocks.append(Block(kind="text", text="\n".join(text_buffer)))
            text_buffer.clear()

    while i < n:
        line = lines[i]
        if (
            _is_table_header_line(line)
            and i + 1 < n
            and _is_separator_line(lines[i + 1])
        ):
            table_lines = [line, lines[i + 1]]
            j = i + 2
            while j < n:
                nxt = lines[j]
                if not nxt.strip():
                    if j + 1 < n and lines[j + 1].lstrip().startswith("|"):
                        table_lines.append(nxt)
                        j += 1
                        continue
                    else:
                        break
                if nxt.lstrip().startswith("|"):
                    table_lines.append(nxt)
                    j += 1
                else:
                    break

            flush_text()
            table = parse_markdown_table("\n".join(table_lines))
            if table is not None and table.rows:
                blocks.append(Block(kind="table", table=table))
            else:
                text_buffer.extend(table_lines)

            i = j
            continue

        text_buffer.append(line)
        i += 1

    flush_text()
    return blocks


# ---------------------------------------------------------------------------
# Convenience
# ---------------------------------------------------------------------------


def has_markdown_table(content: str) -> bool:
    """快速判断文本是否包含 GFM 表格。"""
    if not content:
        return False
    return bool(_QUICK_TABLE_HINT_RE.search(content))
