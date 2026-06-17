# slack-md-tables

A Hermes plugin that **automatically converts markdown tables in outgoing
Slack messages into native Block Kit table blocks**.

Without this plugin, the Slack gateway sends everything through the `text` +
`mrkdwn` path, and markdown tables (`|` rows + separator row) end up displayed
as raw source text like `| a | b |`. With the plugin enabled, table segments
are routed through Block Kit's `blocks` parameter — Slack's Markdown block
natively supports pipe-based tables and renders them as real tables.

> Sister plugin to `feishu-md-tables`: they share the same GFM parsing
> logic, with output adapted for Slack Block Kit and Feishu CardKit v2
> respectively.

## What it does

| Input (markdown)                          | Output (Slack client)                                    |
|-------------------------------------------|----------------------------------------------------------|
| `\| a \| b \|\n\|---...\|\n\| 1 \| 2 \|`  | Markdown block, Slack native table rendering             |
| Mixed text + table                        | Rendered in document order, both segments correct        |
| Large table (> 12k chars)                 | Auto-degrade to Slack native `table` block               |
| Plain text (no tables)                    | Pass-through to original `text` + `mrkdwn` path, unchanged |
| Parse failure                             | Fall back to original `text` path, safe degradation      |

## Install

```bash
# If you cloned the repo into ~/.hermes/plugins/
hermes plugins enable slack-md-tables
# Confirm ~/.hermes/config.yaml has:
#   plugins:
#     enabled:
#       - slack-md-tables
```

Then restart the gateway:

```bash
hermes gateway restart
```

**Zero configuration** — no env vars, no API keys.

## How it works

1. **`register(ctx)`** runs once at startup. It registers the
   `slack_send_table` tool, then monkey-patches **both** Slack send
   paths in Hermes:
   - `gateway.platforms.slack.SlackAdapter.send` — the gateway agent
     response path
   - `tools.send_message_tool._send_slack` — the `send_message` tool's
     independent send path
2. **Each outgoing message** goes through the patched `send()`:
   - No table → call the original `send()` (zero overhead, identical
     behavior)
   - Has a table → parse into a list of `Block(text|table)`, build a
     Block Kit `blocks` array, send via `chat.postMessage`'s `blocks`
     parameter
   - Parse failure → catch the exception, fall back to the original
     `send()` (safe degradation)
3. **Oversized tables** (over the 12,000-char Markdown block limit) →
   degrade to Slack's native `table` block, capped at 100 rows (Slack
   limit).
4. **`reply_to` / `thread_ts`** pass through transparently. Typing
   indicator cleanup, `_bot_message_ts` dedup, and other side-effect
   paths stay consistent with the original `send()`.

The patch is **idempotent and reversible**: run
`hermes plugins disable slack-md-tables` + restart the gateway, and
the original behavior is restored.

## Layout

```
~/.hermes/plugins/slack-md-tables/
├── __init__.py            # register(ctx) entry point
├── plugin.yaml            # manifest
├── parser.py              # markdown → MarkdownTable + split_into_blocks
├── block_builder.py       # MarkdownTable → Block Kit blocks
├── interceptor.py         # monkey-patch (SlackAdapter.send + _send_slack) + tool handler
├── README.md              # this file (English)
├── README.zh.md           # 中文文档
└── tests/
    ├── test_parser_and_builder.py    # 18 unit tests
    └── test_interceptor_e2e.py       # e2e tests against real gateway module
```

Run the test suite:

```bash
cd ~/.hermes/plugins/slack-md-tables
python3 -m unittest discover tests -v
```

## `slack_send_table` tool

The plugin also registers a `slack_send_table` tool that the LLM can
call explicitly — useful when the model wants to opt into building
Block Kit messages proactively:

| Parameter  | Type    | Default   | Description                            |
|------------|---------|-----------|----------------------------------------|
| `content`  | string  | required  | Markdown content containing a GFM table |

Returns a JSON envelope with `success` / `has_table` / `block_count` /
`blocks` fields. **The actual send still goes through the patched
original `send()` path** — the explicit tool path and the automatic
intercept path stay consistent.

## Slack Block Kit reference

The blocks JSON produced by the plugin looks roughly like:

```json
[
  {"type": "markdown", "text": "Some intro text."},
  {"type": "markdown", "text": "| a | b |\n|---|---|\n| 1 | 2 |"},
  {"type": "table", "rows": [...], "column_settings": [...]}
]
```

Normal-size tables use the Markdown block (Slack natively supports pipe
tables); oversized tables degrade to the Table block.

References:
- [Slack Markdown block](https://docs.slack.dev/reference/block-kit/blocks/markdown-block)
- [Slack Table block](https://docs.slack.dev/reference/block-kit/blocks/table-block)
- [Hermes plugin guide](https://hermes-agent.nousresearch.com/docs/guides/build-a-hermes-plugin)

## Caveats

- **Pipe `|` escaping**: `\|` inside table cell content is unescaped
  back to `|` (standard GFM behavior).
- **Alignment syntax**: standard GFM `:---` (left), `:---:` (center),
  `---:` (right) are all supported.
- **Tables inside code blocks** are intentionally **not** converted —
  they stay as literal text inside the code block. This matches
  Slack's Markdown block behavior.
- **Slack Markdown block character limit**: 12,000 chars per
  `chat.postMessage` call. Oversized messages are split by paragraph;
  single paragraphs that still exceed the limit are split by
  character.
- **Oversized table degradation to Table block**: Slack Table block is
  capped at 100 rows, unlimited columns. Tables over 100 rows are
  truncated to the first 100 rows (no error is raised — watch for
  this).
- **Slack platform version compatibility**: tested against
  `SlackAdapter` in `gateway/platforms/slack.py` (HEAD Jun 2026), with
  a fallback to the `SlackPlatform` alias for future renames.

## License

MIT

## Changelog

Release notes live in [`CHANGELOG.md`](./CHANGELOG.md).
