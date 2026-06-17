# Changelog

All notable changes to `slack-md-tables` are documented here.
The format is loosely based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-06-17

**First public release.**

**Added:**
- Auto-convert markdown tables in outgoing Slack messages to Block Kit
  blocks for native table rendering.
- Monkey-patches **both** Slack send paths in Hermes:
  - `gateway.platforms.slack.SlackAdapter.send` — the gateway agent
    response path
  - `tools.send_message_tool._send_slack` — the `send_message` tool
    path
- Explicit `slack_send_table` LLM tool (registers alongside the
  patched send) for cases where the model wants to opt in.
- Markdown block rendering for normal-size tables (Slack Markdown
  block natively supports pipe-based tables).
- Auto-degrade to Slack native `table` block for tables that exceed
  the ~12,000 char Markdown block limit.
- Idempotent install / uninstall (re-running the patch is a no-op;
  `uninstall()` restores original methods).
- Safe degradation: any parse or build failure falls back to the
  original `text` + `mrkdwn` send path — no behavior regression for
  users who never use markdown tables.

**Notes:**
- Zero configuration required. No env vars, no API keys.
- `SlackAdapter.send` returns a `SendResult` to match the original
  signature; both patched paths are async.
- Pure-local pure-functions for parsing and block building — no
  network I/O, no env reads.
