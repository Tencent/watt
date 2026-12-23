# -*- coding: utf-8 -*-
"""
WeCom (企业微信) Group Robot Notification Provider

Uses the WeCom group robot webhook API to send notifications.
Docs: https://developer.work.weixin.qq.com/document/path/91770

Supported message types:
    - text: Plain text with optional @mentions
    - markdown: Rich text with limited Markdown syntax

Limitations:
    - Max 20 messages per minute per robot
    - Markdown max 4096 bytes (UTF-8)
    - Text max 2048 bytes (UTF-8)
    - Markdown does NOT support @mentions (use text type for that)
"""

import json
import logging
import re
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

from ..base import NotificationProvider, validate_notification_url

_logger = logging.getLogger(__name__)

# WeCom markdown hard limit (bytes, UTF-8)
_WECOM_MD_MAX_BYTES = 4096
# Reserve bytes for the truncation suffix
_WECOM_MD_RESERVE = 64

# Pre-compiled patterns for SVN issue line conversion
# Matches: "🔴 **[Error] VOL-001** · ObjectName"
_RE_ERROR_LINE = re.compile(r'🔴\s*\*\*\[Error\]\s*([\w-]+)\*\*\s*·(.*)')
# Matches: "▲ **[Warning] ATT-001** · ObjectName"
_RE_WARNING_LINE = re.compile(r'▲\s*\*\*\[Warning\]\s*([\w-]+)\*\*\s*·(.*)')


def _convert_to_wecom_md(content: str) -> str:
    """Convert generic text/markdown content to WeCom-compatible markdown.

    WeCom markdown supports:
        - Headers: # to ######
        - Bold: **text**  (but NOT in all contexts — avoid relying on it)
        - Inline code: `code`
        - Quote block: > text
        - Font color tags: <font color="info|comment|warning">text</font>
          info=green, comment=gray, warning=orange/red

    Transformations applied:
        🔴 **[Error] RULE** · Object
            → ><font color="warning">[Error] RULE</font> · Object

        ▲ **[Warning] RULE** · Object
            → ><font color="comment">[Warning] RULE</font> · Object
    """
    out_lines: list[str] = []
    for line in content.split("\n"):
        m_err = _RE_ERROR_LINE.match(line)
        if m_err:
            rule_id = m_err.group(1)
            rest = m_err.group(2)  # " · ObjectName" portion
            out_lines.append(
                f'><font color="warning">[Error] {rule_id}</font> ·{rest}'
            )
            continue

        m_warn = _RE_WARNING_LINE.match(line)
        if m_warn:
            rule_id = m_warn.group(1)
            rest = m_warn.group(2)
            out_lines.append(
                f'><font color="comment">[Warning] {rule_id}</font> ·{rest}'
            )
            continue

        out_lines.append(line)

    return "\n".join(out_lines)


def _truncate_utf8(text: str, max_bytes: int, suffix: str = "\n\n…（内容过长）") -> str:
    """Truncate *text* so that its UTF-8 encoding fits within *max_bytes*."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    # Leave room for the suffix
    suffix_bytes = len(suffix.encode("utf-8"))
    keep = max_bytes - suffix_bytes
    truncated = encoded[:keep].decode("utf-8", errors="ignore")
    return truncated + suffix


class WeComProvider(NotificationProvider):
    """WeCom (企业微信) group robot notification provider.

    Args:
        webhook_url: Full webhook URL, e.g.
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx"
        msg_type: Message type, "text" or "markdown" (default: "markdown").
        mentioned_list: Optional list of user IDs to @mention (text type only).
                        Use ["@all"] to mention everyone.
    """

    def __init__(self, webhook_url: str, msg_type: str = "markdown",
                 mentioned_list: list = None):
        self._url = webhook_url
        self._msg_type = msg_type if msg_type in ("text", "markdown") else "markdown"
        self._mentioned_list = mentioned_list or []

    @property
    def name(self) -> str:
        return "WeCom"

    def send(self, title: str, content: str) -> bool:
        """Send notification to WeCom group robot.

        For markdown type, formats as:
            ## <title>
            <content>  (converted to WeCom-compatible markdown)

        For text type, formats as:
            [<title>] <content>

        Args:
            title: Notification title.
            content: Notification body text.

        Returns:
            True on success (errcode == 0), False otherwise.
        """
        try:
            target_url = validate_notification_url(self._url)
        except ValueError as e:
            _logger.error("WeCom URL rejected: %s", e)
            return False

        if self._msg_type == "markdown":
            payload = self._build_markdown_payload(title, content)
        else:
            payload = self._build_text_payload(title, content)

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(target_url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")

        try:
            with urlopen(req, timeout=10) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
                errcode = resp_data.get("errcode", -1)
                if errcode == 0:
                    return True
                _logger.warning("WeCom returned errcode %s: %s",
                                errcode, resp_data.get("errmsg"))
                return False
        except HTTPError as e:
            _logger.error("WeCom HTTP error %s: %s", e.code, e.reason)
            return False
        except (URLError, OSError) as e:
            _logger.error("WeCom network error: %s", e)
            return False

    def _build_markdown_payload(self, title: str, content: str) -> dict:
        """Build WeCom markdown message payload.

        Converts the generic SVN review content (which uses emoji + **bold**
        for issue lines) into WeCom-native markdown using <font color> tags
        and > quote blocks for better visual rendering.

        WeCom markdown syntax supported:
            - Headers: # to ######
            - Bold: **text**
            - Links: [text](url)
            - Inline code: `code`
            - Quote: > text
            - Font colors: <font color="warning">text</font>
              (info=green, comment=gray, warning=orange/red)

        The final string is hard-capped at 4096 UTF-8 bytes (WeCom limit).
        """
        wecom_content = _convert_to_wecom_md(content)
        md_content = f"## {title}\n\n{wecom_content}"
        md_content = _truncate_utf8(md_content, _WECOM_MD_MAX_BYTES)

        return {
            "msgtype": "markdown",
            "markdown": {
                "content": md_content,
            }
        }

    def _build_text_payload(self, title: str, content: str) -> dict:
        """Build WeCom text message payload with optional @mentions."""
        text_content = _truncate_utf8(f"[{title}]\n{content}", 2048)

        payload = {
            "msgtype": "text",
            "text": {
                "content": text_content,
            }
        }

        if self._mentioned_list:
            payload["text"]["mentioned_list"] = self._mentioned_list

        return payload
