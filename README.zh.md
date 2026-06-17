# slack-md-tables

一个 Hermes 插件：**自动把出站 Slack 消息中的 markdown 表格转换为 Block Kit
原生的表格块**渲染。

不加这个插件时，Slack gateway 走 `text` + `mrkdwn` 路径，markdown 表格
（`|` 开头的行 + 分隔行）会被 Slack 客户端当成普通文本显示成 `| a | b |`
这种源码。加了之后，表格段会走 Block Kit `blocks` 参数，Slack Markdown
block 原生支持 pipe-based 表格，渲染成真正的表格。

> 与 `feishu-md-tables` 是姊妹插件：解析器共享同一套 GFM 解析逻辑，
> 输出分别针对 Slack Block Kit 和飞书 CardKit v2 做了适配。

英文文档见 [`README.md`](./README.md)。

## What it does / 功能对照

| 输入（markdown）                          | 输出（Slack 客户端）                                    |
|-------------------------------------------|--------------------------------------------------------|
| `\| a \| b \|\n\|---...\|\n\| 1 \| 2 \|`  | Markdown block，Slack 原生表格渲染                      |
| 文本 + 表格混合                            | 同一消息中按文档顺序混合，文本段/表格段都正确          |
| 大表（> 12k chars）                        | 自动降级为 Slack 原生 `table` block                    |
| 纯文本（无表格）                           | 透传走原 `text` + `mrkdwn` 路径，行为完全不变          |
| 解析失败                                  | 回退原 `text` 路径，安全降级                            |

## Install / 安装

```bash
# 如果你是把仓库 clone 到 ~/.hermes/plugins/ 下面
hermes plugins enable slack-md-tables
# 确认 ~/.hermes/config.yaml 里：
#   plugins:
#     enabled:
#       - slack-md-tables
```

然后重启 gateway：

```bash
hermes gateway restart
```

**零配置** —— 无需环境变量、无需 API key。

## How it works / 工作原理

1. **`register(ctx)`** 启动时跑一次。注册 `slack_send_table` 工具，然后
   对 Hermes 的**两条** Slack 发送路径打 monkey-patch：
   - `gateway.platforms.slack.SlackAdapter.send` —— Gateway agent 响应的发送路径
   - `tools.send_message_tool._send_slack` —— `send_message` 工具的独立发送路径
2. **每条出站消息** 走补丁后的 `send()`：
   - 无表格 → 调原 `send()`（零开销，行为不变）
   - 有表格 → 解析为 `Block(text|table)` 列表，构建 Block Kit `blocks` 数组，
     用 `chat.postMessage` 的 `blocks` 参数发送
   - 解析失败 → 捕获异常，回退原 `send()`（安全降级）
3. **超大表格**（超过 12,000 chars 的 Markdown block 上限）→ 降级为 Slack
   原生 `table` block，最多 100 行（Slack 限制）。
4. **reply_to / thread_ts** 透传；typing indicator 清理、`_bot_message_ts`
   去重等副作用路径都和原 `send()` 一致。

补丁**幂等且可逆**：`hermes plugins disable slack-md-tables` + 重启
gateway 即恢复原行为。

## Layout / 目录结构

```
~/.hermes/plugins/slack-md-tables/
├── __init__.py            # register(ctx) entry point
├── plugin.yaml            # manifest
├── parser.py              # markdown → MarkdownTable + split_into_blocks
├── block_builder.py       # MarkdownTable → Block Kit blocks
├── interceptor.py         # monkey-patch (SlackAdapter.send + _send_slack) + tool handler
├── README.md              # 英文文档
├── README.zh.md           # 本文件（中文）
└── tests/
    ├── test_parser_and_builder.py    # 18 unit tests
    └── test_interceptor_e2e.py       # e2e tests against real gateway module
```

跑测试套件：

```bash
cd ~/.hermes/plugins/slack-md-tables
python3 -m unittest discover tests -v
```

## `slack_send_table` 工具

插件同时注册一个 LLM 可以显式调用的 `slack_send_table` 工具 —— 当模型
想主动构造 Block Kit 消息时用：

| 参数      | 类型    | 默认       | 说明                              |
|-----------|---------|-----------|----------------------------------|
| `content` | string  | required  | 含 GFM 表格的 markdown 内容      |

返回 JSON 信封，包含 `success` / `has_table` / `block_count` / `blocks`
等字段。**实际发送仍走补丁后的原 `send()` 通道** —— 显式工具路径和自动
拦截路径保持一致。

## Slack Block Kit reference / 块结构参考

插件生成的 blocks JSON 大致长这样：

```json
[
  {"type": "markdown", "text": "前面一段说明文字"},
  {"type": "markdown", "text": "| a | b |\n|---|---|\n| 1 | 2 |"},
  {"type": "table", "rows": [...], "column_settings": [...]}
]
```

正常大小的表格用 Markdown block（Slack 原生支持 pipe tables），超大表
降级为 Table block。

参考：
- [Slack Markdown block](https://docs.slack.dev/reference/block-kit/blocks/markdown-block)
- [Slack Table block](https://docs.slack.dev/reference/block-kit/blocks/table-block)
- [Hermes plugin guide](https://hermes-agent.nousresearch.com/docs/zh-Hans/guides/build-a-hermes-plugin)

## Caveats / 注意事项

- **分号 `|` 转义**：表格单元格内容里的 `\|` 会被还原成 `|`（标准 GFM
  行为）。
- **对齐语法**：标准 GFM `:---`（左）/ `:---:`（中）/ `---:`（右）都支持。
- **code block 内的表格**：故意**不**转换 —— 它们保持代码块内的字面文本。
  这是 Slack markdown block 的预期行为。
- **Slack Markdown block 字符上限**：单次 `chat.postMessage` 累计 12,000
  chars；超过会自动按段落切分，单段仍超限时按字符切。
- **超大表降级为 Table block**：Slack Table block 限 100 行，列不限。
  超 100 行时只取前 100 行（不报错但会截断，注意）。
- **Slack 平台版本兼容**：已测 `gateway/platforms/slack.py` 的
  `SlackAdapter` 类名（HEAD Jun 2026），回退到 `SlackPlatform` 别名
  以应对未来重命名。

## License

MIT

## Changelog

发布记录在 [`CHANGELOG.md`](./CHANGELOG.md)。
