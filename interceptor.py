"""Slack 平台发送方法的 monkey-patch 拦截器。

Hermes 有**两条** Slack 发送路径需要 patch：

1. ``SlackAdapter.send()``（``gateway/platforms/slack.py``）
   — Gateway agent 响应的发送路径。
2. ``_send_slack()``（``tools/send_message_tool.py``）
   — ``send_message`` 工具的独立发送路径，直接调 Slack API。

两条路径目前都只用 ``text`` + ``mrkdwn`` 发送，不使用 Block Kit，
导致 markdown 表格无法正确渲染。

本拦截器在两条路径都检测到表格时，改为使用 Block Kit ``blocks`` 参数发送。

设计要点：
* 幂等：多次调用 install() 不会叠加 patch
* 容错：解析失败时走原方法
* 最小侵入：只修改 API kwargs
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from .block_builder import BlockKitConfig, build_blocks
from .parser import has_markdown_table, split_into_blocks

logger = logging.getLogger("hermes.plugins.slack_md_tables")

_INSTALLED = False
_ORIGINAL_SEND = None       # SlackAdapter.send (unbound)
_ORIGINAL_SEND_SLACK = None  # tools.send_message_tool._send_slack (module-level)


# ---------------------------------------------------------------------------
# Shared: build blocks from content
# ---------------------------------------------------------------------------

def _try_build_blocks(content: str):
    """Try to parse and build Slack blocks from content.

    Returns (blocks_list, parsed_blocks) or (None, None) if no table.
    """
    if not has_markdown_table(content):
        return None, None
    try:
        parsed_blocks = split_into_blocks(content)
    except Exception as exc:
        logger.warning("[slack-md-tables] split_into_blocks failed: %s", exc)
        return None, None

    has_table = any(b.kind == "table" for b in parsed_blocks)
    if not has_table:
        return None, None

    try:
        cfg = BlockKitConfig()
        slack_blocks = build_blocks(content, parsed_blocks, cfg)
        return slack_blocks, parsed_blocks
    except Exception as exc:
        logger.warning("[slack-md-tables] block build failed: %s", exc)
        return None, None


# ---------------------------------------------------------------------------
# Patch 1: SlackAdapter.send
# ---------------------------------------------------------------------------

async def _patched_adapter_send(original_func, self, chat_id: str, content: str, **kwargs):
    """替换后的 SlackAdapter.send() 核心逻辑。"""
    slack_blocks, _ = _try_build_blocks(content)
    if not slack_blocks:
        return await original_func(self, chat_id, content, **kwargs)

    from gateway.platforms.base import SendResult

    try:
        thread_ts = self._resolve_thread_ts(
            kwargs.get("reply_to"),
            kwargs.get("metadata"),
        )
        broadcast = self.config.extra.get("reply_broadcast", False)

        api_kwargs: Dict[str, Any] = {
            "channel": chat_id,
            "blocks": slack_blocks,
            "text": content[:3000],  # fallback text (Slack requires it)
            "mrkdwn": True,
        }
        if thread_ts:
            api_kwargs["thread_ts"] = thread_ts
            if broadcast:
                api_kwargs["reply_broadcast"] = True

        result = await self._get_client(chat_id).chat_postMessage(**api_kwargs)

        # Clear typing indicator
        if thread_ts:
            await self.stop_typing(chat_id)

        # Track sent message
        sent_ts = result.get("ts") if result else None
        if sent_ts:
            self._bot_message_ts.add(sent_ts)
            if thread_ts:
                self._bot_message_ts.add(thread_ts)
            if len(self._bot_message_ts) > self._BOT_TS_MAX:
                excess = len(self._bot_message_ts) - self._BOT_TS_MAX // 2
                for old_ts in list(self._bot_message_ts)[:excess]:
                    self._bot_message_ts.discard(old_ts)

        return SendResult(
            success=True,
            message_id=sent_ts,
            raw_response=result,
        )

    except Exception as e:
        logger.error("[slack-md-tables] blocks send failed, falling back: %s", e)
        return await original_func(self, chat_id, content, **kwargs)


# ---------------------------------------------------------------------------
# Patch 2: _send_slack (send_message tool)
# ---------------------------------------------------------------------------

async def _patched_send_slack(original_func, token, chat_id, message, thread_ts=None):
    """替换后的 _send_slack() 核心逻辑。

    当消息含表格时，用 blocks 参数发送；否则走原方法。
    """
    slack_blocks, _ = _try_build_blocks(message)
    if not slack_blocks:
        return await original_func(token, chat_id, message, thread_ts=thread_ts)

    try:
        import aiohttp
        from gateway.platforms.base import resolve_proxy_url, proxy_kwargs_for_aiohttp

        _proxy = resolve_proxy_url()
        _sess_kw, _req_kw = proxy_kwargs_for_aiohttp(_proxy)
        url = "https://slack.com/api/chat.postMessage"
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        payload: Dict[str, Any] = {
            "channel": chat_id,
            "blocks": slack_blocks,
            "text": message[:3000],  # fallback text
            "mrkdwn": True,
        }
        if thread_ts:
            payload["thread_ts"] = thread_ts

        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30), **_sess_kw
        ) as session:
            async with session.post(url, headers=headers, json=payload, **_req_kw) as resp:
                data = await resp.json()
                if data.get("ok"):
                    logger.info(
                        "[slack-md-tables] blocks send succeeded via _send_slack"
                    )
                    return {
                        "success": True,
                        "platform": "slack",
                        "chat_id": chat_id,
                        "message_id": data.get("ts"),
                    }
                logger.warning(
                    "[slack-md-tables] blocks send API error: %s; falling back",
                    data.get("error"),
                )
                return await original_func(token, chat_id, message, thread_ts=thread_ts)

    except Exception as e:
        logger.error("[slack-md-tables] blocks send failed, falling back: %s", e)
        return await original_func(token, chat_id, message, thread_ts=thread_ts)


# ---------------------------------------------------------------------------
# Install / Uninstall
# ---------------------------------------------------------------------------

def _install_on_slack_module() -> bool:
    """Patch SlackAdapter.send。"""
    global _INSTALLED, _ORIGINAL_SEND
    if _INSTALLED:
        return True

    try:
        from gateway.platforms import slack as slack_mod
    except Exception as exc:
        logger.info("[slack-md-tables] gateway.platforms.slack not importable: %s", exc)
        return False

    cls = (
        getattr(slack_mod, "SlackAdapter", None)
        or getattr(slack_mod, "SlackPlatform", None)
    )
    if cls is None:
        logger.info("[slack-md-tables] SlackAdapter class not found")
        return False

    _ORIGINAL_SEND = cls.send  # unbound function

    async def patched(self, chat_id: str, content: str, **kwargs):
        return await _patched_adapter_send(_ORIGINAL_SEND, self, chat_id, content, **kwargs)

    cls.send = patched
    _INSTALLED = True
    logger.info("[slack-md-tables] Installed: SlackAdapter.send patched")
    return True


def _install_on_send_message_tool() -> bool:
    """Patch tools.send_message_tool._send_slack。"""
    global _ORIGINAL_SEND_SLACK

    try:
        from tools import send_message_tool as smt_mod
    except Exception as exc:
        logger.info(
            "[slack-md-tables] tools.send_message_tool not importable: %s", exc
        )
        return False

    func = getattr(smt_mod, "_send_slack", None)
    if func is None:
        logger.info("[slack-md-tables] _send_slack not found on send_message_tool module")
        return False

    _ORIGINAL_SEND_SLACK = func

    async def patched(token, chat_id, message, thread_ts=None):
        return await _patched_send_slack(_ORIGINAL_SEND_SLACK, token, chat_id, message, thread_ts)

    smt_mod._send_slack = patched
    logger.info("[slack-md-tables] Installed: send_message_tool._send_slack patched")
    return True


def install() -> bool:
    """对外入口：尝试打 patch（两条路径）。"""
    ok1 = _install_on_slack_module()
    ok2 = _install_on_send_message_tool()
    return ok1 or ok2


def uninstall() -> bool:
    """还原所有 monkey-patch。"""
    global _INSTALLED, _ORIGINAL_SEND, _ORIGINAL_SEND_SLACK

    # 1) SlackAdapter.send
    if _INSTALLED:
        try:
            from gateway.platforms import slack as slack_mod
            cls = (
                getattr(slack_mod, "SlackAdapter", None)
                or getattr(slack_mod, "SlackPlatform", None)
            )
            if cls is not None and _ORIGINAL_SEND is not None:
                cls.send = _ORIGINAL_SEND
        except Exception:
            pass
    _INSTALLED = False
    _ORIGINAL_SEND = None

    # 2) _send_slack
    if _ORIGINAL_SEND_SLACK is not None:
        try:
            from tools import send_message_tool as smt_mod
            smt_mod._send_slack = _ORIGINAL_SEND_SLACK
        except Exception:
            pass
    _ORIGINAL_SEND_SLACK = None

    logger.info("[slack-md-tables] Uninstalled")
    return True
