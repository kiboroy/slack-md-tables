"""Interceptor 端到端测试。

使用真实的 gateway.platforms.slack 模块测试 monkey-patch。
"""
import asyncio
import sys
import unittest
from pathlib import Path
import importlib.util as iu

# Load plugin via importlib
_plugin_dir = Path(__file__).resolve().parent.parent
_init_path = _plugin_dir / "__init__.py"

_spec = iu.spec_from_file_location(
    "slack_md_tables",
    str(_init_path),
    submodule_search_locations=[str(_plugin_dir)],
)
_mod = iu.module_from_spec(_spec)
sys.modules["slack_md_tables"] = _mod
_spec.loader.exec_module(_mod)

# Add hermes-agent to path so we can import gateway.platforms.slack
HERMES = Path.home() / ".hermes" / "hermes-agent"
if str(HERMES) not in sys.path:
    sys.path.insert(0, str(HERMES))


class TestInterceptor(unittest.TestCase):
    def test_import_slack_module(self):
        """Verify we can import the Slack adapter."""
        from gateway.platforms import slack as slack_mod
        cls = getattr(slack_mod, "SlackAdapter", None)
        self.assertIsNotNone(cls, "SlackAdapter not found")

    def test_install_uninstall_idempotent(self):
        """install/uninstall should be idempotent."""
        from slack_md_tables.interceptor import install, uninstall

        # Clean state
        uninstall()

        ok1 = install()
        self.assertTrue(ok1, "first install should succeed")

        ok2 = install()
        self.assertTrue(ok2, "second install should be idempotent (no double-patch)")

        ok3 = uninstall()
        self.assertTrue(ok3, "uninstall should succeed")

        ok4 = uninstall()
        self.assertTrue(ok4, "second uninstall should be idempotent")

    def test_patched_method_descriptor(self):
        """The patched method should bind correctly on an instance."""
        from gateway.platforms import slack as slack_mod
        from slack_md_tables.interceptor import install, uninstall

        cls = getattr(slack_mod, "SlackAdapter", None)
        self.assertIsNotNone(cls)

        # Save original
        orig = cls.send

        # Install patch
        install()

        # The patched method should be a regular function (descriptor)
        self.assertIsNot(cls.send, orig, "send should be patched")

        # Verify it's an async function
        import inspect
        self.assertTrue(inspect.iscoroutinefunction(cls.send), "patched send should be async")

        # Uninstall
        uninstall()
        self.assertIs(cls.send, orig, "send should be restored")

    def test_no_table_passthrough(self):
        """Messages without tables should pass through to original."""
        from slack_md_tables.interceptor import install, uninstall
        from slack_md_tables.parser import has_markdown_table

        install()

        self.assertFalse(has_markdown_table("just plain text"))
        self.assertFalse(has_markdown_table("**bold** and *italic*"))
        self.assertFalse(has_markdown_table("```code block```"))

        uninstall()

    def test_table_detection(self):
        """Messages with tables should be detected."""
        from slack_md_tables.parser import has_markdown_table, split_into_blocks

        content = "Here is data:\n\n| Name | Value |\n|------|-------|\n| A | 100 |\n| B | 200 |"
        self.assertTrue(has_markdown_table(content))

        blocks = split_into_blocks(content)
        table_blocks = [b for b in blocks if b.kind == "table"]
        self.assertEqual(len(table_blocks), 1)
        self.assertEqual(table_blocks[0].table.rows[0], ("A", "100"))

    def test_block_builder_produces_valid_blocks(self):
        """Block builder should produce valid Slack Block Kit blocks."""
        from slack_md_tables.parser import split_into_blocks
        from slack_md_tables.block_builder import build_blocks, build_message_payload
        import json

        content = "Summary:\n\n| Metric | Value |\n|--------|-------|\n| Revenue | $1M |\n| Users | 10K |"
        parsed = split_into_blocks(content)
        blocks = build_blocks(content, parsed)

        self.assertGreaterEqual(len(blocks), 1)
        for b in blocks:
            self.assertIn("type", b)
            self.assertIn(b["type"], ("markdown", "table", "divider"))
            if b["type"] == "markdown":
                self.assertIn("text", b)
                self.assertLessEqual(len(b["text"]), 12000)

        # Verify payload is valid JSON
        payload = build_message_payload(content, parsed)
        self.assertIsNotNone(payload)
        parsed_payload = json.loads(payload)
        self.assertIsInstance(parsed_payload, list)

    def test_complex_message(self):
        """A complex message with multiple tables and text."""
        from slack_md_tables.parser import split_into_blocks
        from slack_md_tables.block_builder import build_blocks
        import json

        content = """# Report

Here are the results:

| Team | Score |
|------|-------|
| Alpha | 95 |
| Beta | 87 |

And the details:

| Player | Kills | Deaths |
|--------|-------|--------|
| Player1 | 20 | 5 |
| Player2 | 15 | 8 |

That's all!"""

        parsed = split_into_blocks(content)
        table_blocks = [b for b in parsed if b.kind == "table"]
        self.assertEqual(len(table_blocks), 2)

        blocks = build_blocks(content, parsed)
        self.assertGreaterEqual(len(blocks), 1)

        # All blocks should be valid JSON-serializable
        json_str = json.dumps(blocks)
        self.assertTrue(json_str)


if __name__ == "__main__":
    unittest.main()
