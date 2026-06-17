"""Parser + block_builder 单元测试。"""
import sys
import unittest
from pathlib import Path
import importlib.util as iu

# Load plugin via importlib (hyphenated directory name)
_plugin_dir = Path(__file__).resolve().parent.parent
_init_path = _plugin_dir / "__init__.py"

# Setup sys.modules for relative imports
_spec = iu.spec_from_file_location(
    "slack_md_tables",
    str(_init_path),
    submodule_search_locations=[str(_plugin_dir)],
)
_mod = iu.module_from_spec(_spec)
sys.modules["slack_md_tables"] = _mod
_spec.loader.exec_module(_mod)

from slack_md_tables.parser import (
    Block,
    MarkdownTable,
    has_markdown_table,
    parse_markdown_table,
    split_into_blocks,
)
from slack_md_tables.block_builder import (
    BlockKitConfig,
    build_blocks,
    build_message_payload,
    _table_to_markdown,
    _native_table_block,
)


class TestHasMarkdownTable(unittest.TestCase):
    def test_has_table_simple(self):
        content = "Here is a table:\n| A | B |\n|---|---|\n| 1 | 2 |"
        self.assertTrue(has_markdown_table(content))

    def test_no_table(self):
        self.assertFalse(has_markdown_table("just plain text"))
        self.assertFalse(has_markdown_table(""))
        self.assertFalse(has_markdown_table(None))

    def test_no_table_partial(self):
        self.assertFalse(has_markdown_table("| A | B |\nno separator here"))


class TestParseMarkdownTable(unittest.TestCase):
    def test_parse_basic(self):
        md = "| Name | Age |\n|------|-----|\n| Alice | 30 |\n| Bob | 25 |"
        t = parse_markdown_table(md)
        self.assertIsNotNone(t)
        self.assertEqual(len(t.columns), 2)
        self.assertEqual(t.columns[0].name, "Name")
        self.assertEqual(t.columns[1].name, "Age")
        self.assertEqual(len(t.rows), 2)
        self.assertEqual(t.rows[0], ("Alice", "30"))
        self.assertEqual(t.rows[1], ("Bob", "25"))

    def test_parse_alignment(self):
        md = "| L | C | R |\n|:---|:---:|---:|\n| a | b | c |"
        t = parse_markdown_table(md)
        self.assertEqual(t.columns[0].align, "left")
        self.assertEqual(t.columns[1].align, "center")
        self.assertEqual(t.columns[2].align, "right")

    def test_parse_empty(self):
        self.assertIsNone(parse_markdown_table(""))
        self.assertIsNone(parse_markdown_table("not a table"))

    def test_parse_no_data_rows(self):
        md = "| A | B |\n|---|---|"
        t = parse_markdown_table(md)
        self.assertIsNotNone(t)
        self.assertEqual(len(t.rows), 0)

    def test_parse_mismatched_columns(self):
        md = "| A | B | C |\n|---|---|---|\n| 1 | 2 |"
        t = parse_markdown_table(md)
        self.assertIsNotNone(t)
        self.assertEqual(t.rows[0], ("1", "2", ""))  # padded

    def test_parse_extra_columns(self):
        md = "| A |\n|---|\n| 1 | 2 | 3 |"
        t = parse_markdown_table(md)
        self.assertIsNotNone(t)
        self.assertEqual(t.rows[0], ("1",))  # truncated


class TestSplitIntoBlocks(unittest.TestCase):
    def test_split_text_only(self):
        blocks = split_into_blocks("hello\nworld")
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].kind, "text")
        self.assertEqual(blocks[0].text, "hello\nworld")

    def test_split_table_only(self):
        md = "| A | B |\n|---|---|\n| 1 | 2 |"
        blocks = split_into_blocks(md)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].kind, "table")
        self.assertIsNotNone(blocks[0].table)
        self.assertEqual(blocks[0].table.rows[0], ("1", "2"))

    def test_split_mixed(self):
        content = "Before table\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\nAfter table"
        blocks = split_into_blocks(content)
        self.assertEqual(len(blocks), 3)
        self.assertEqual(blocks[0].kind, "text")
        self.assertIn("Before table", blocks[0].text)
        self.assertEqual(blocks[1].kind, "table")
        self.assertEqual(blocks[2].kind, "text")
        self.assertIn("After table", blocks[2].text)

    def test_split_multiple_tables(self):
        content = (
            "| A |\n|---|\n| 1 |\n\n"
            "Middle text\n\n"
            "| B |\n|---|\n| 2 |"
        )
        blocks = split_into_blocks(content)
        self.assertEqual(len(blocks), 3)
        self.assertEqual(blocks[0].kind, "table")
        self.assertEqual(blocks[1].kind, "text")
        self.assertEqual(blocks[2].kind, "table")

    def test_split_empty(self):
        self.assertEqual(split_into_blocks(""), [])
        self.assertEqual(split_into_blocks(None), [])


class TestTableToMarkdown(unittest.TestCase):
    def test_table_to_md_roundtrip(self):
        md = "| Name | Age |\n|------|-----|\n| Alice | 30 |"
        t = parse_markdown_table(md)
        result = _table_to_markdown(t)
        self.assertIn("| Name | Age |", result)
        self.assertIn("| --- | --- |", result)
        self.assertIn("| Alice | 30 |", result)


class TestBuildBlocks(unittest.TestCase):
    def test_build_blocks_no_table(self):
        blocks = build_blocks("hello", split_into_blocks("hello"))
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["type"], "markdown")
        self.assertIn("hello", blocks[0]["text"])

    def test_build_blocks_with_table(self):
        content = "Info:\n\n| A | B |\n|---|---|\n| 1 | 2 |"
        parsed = split_into_blocks(content)
        blocks = build_blocks(content, parsed)
        # Should have markdown blocks (text + table rendered as markdown)
        self.assertGreaterEqual(len(blocks), 1)
        self.assertTrue(all(b["type"] == "markdown" for b in blocks))
        # Check table is in one of the blocks
        all_text = " ".join(b["text"] for b in blocks)
        self.assertIn("| A | B |", all_text)

    def test_build_blocks_large_table_native(self):
        """A table exceeding the char limit should use native Table block."""
        # Create a large table
        header = "| " + " | ".join(f"Col{i}" for i in range(20)) + " |"
        sep = "| " + " | ".join("---" for _ in range(20)) + " |"
        rows = []
        for r in range(200):
            row = "| " + " | ".join(f"cell_{r}_{c}" for c in range(20)) + " |"
            rows.append(row)
        content = header + "\n" + sep + "\n" + "\n".join(rows)

        parsed = split_into_blocks(content)
        cfg = BlockKitConfig(use_native_table_for_large=True)
        blocks = build_blocks(content, parsed, cfg)

        # Should have at least one native table block
        table_blocks = [b for b in blocks if b["type"] == "table"]
        self.assertGreaterEqual(len(table_blocks), 1)
        # Native table should have rows
        self.assertGreater(len(table_blocks[0]["rows"]), 1)


class TestBuildMessagePayload(unittest.TestCase):
    def test_payload_no_table(self):
        content = "just text"
        parsed = split_into_blocks(content)
        self.assertIsNone(build_message_payload(content, parsed))

    def test_payload_with_table(self):
        content = "| A | B |\n|---|---|\n| 1 | 2 |"
        parsed = split_into_blocks(content)
        payload = build_message_payload(content, parsed)
        self.assertIsNotNone(payload)
        import json
        blocks = json.loads(payload)
        self.assertIsInstance(blocks, list)
        self.assertGreaterEqual(len(blocks), 1)


class TestNativeTableBlock(unittest.TestCase):
    def test_native_table_block(self):
        md = "| Name | Age |\n|------|-----|\n| Alice | 30 |\n| Bob | 25 |"
        t = parse_markdown_table(md)
        block = _native_table_block(t)
        self.assertEqual(block["type"], "table")
        self.assertEqual(len(block["rows"]), 3)  # header + 2 data
        self.assertEqual(block["rows"][0][0]["text"], "Name")
        self.assertEqual(block["rows"][1][0]["text"], "Alice")
        self.assertEqual(len(block["column_settings"]), 2)
        self.assertEqual(block["column_settings"][0]["align"], "left")


if __name__ == "__main__":
    unittest.main()
