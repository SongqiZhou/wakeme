"""Chat/webhook notifiers with real, platform-native payloads.

Feishu/Lark interactive card · DingTalk markdown · Slack Block Kit · Discord embed ·
Telegram Bot API (HTML) · generic JSON webhook.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import time
import urllib.parse
from typing import Any, Callable

import httpx

from ..models import ChannelConfig, IntelReport, Urgency, WatchSpec
from ..utils import to_iso, truncate, utcnow

__all__ = [
    "WebhookNotifier",
    "NotifyError",
    "build_feishu_card",
    "build_dingtalk_markdown",
    "build_slack_blocks",
    "build_discord_embed",
    "build_telegram_message",
    "build_generic_payload",
    "WEBHOOK_CHANNELS",
]


class NotifyError(RuntimeError):
    pass


URGENCY_EMOJI = {
    Urgency.CRITICAL: "🚨", Urgency.HIGH: "🔥", Urgency.MEDIUM: "⚠️", Urgency.LOW: "ℹ️", Urgency.NONE: "·",
}
FEISHU_TEMPLATE = {
    Urgency.CRITICAL: "red", Urgency.HIGH: "orange", Urgency.MEDIUM: "yellow",
    Urgency.LOW: "blue", Urgency.NONE: "grey",
}
DISCORD_COLOR = {
    Urgency.CRITICAL: 0xE53935, Urgency.HIGH: 0xFB8C00, Urgency.MEDIUM: 0xFDD835,
    Urgency.LOW: 0x26C6DA, Urgency.NONE: 0x9E9E9E,
}


def _label(report: IntelReport) -> str:
    return f"{URGENCY_EMOJI[report.urgency]} [{report.urgency.value.upper()}]"


def _watch_line(watch: WatchSpec | None) -> str:
    return f"{watch.name} (#{watch.id})" if watch else "Watchhound"


# ------------------------------------------------------------------ builders
def build_feishu_card(report: IntelReport, watch: WatchSpec | None = None) -> dict[str, Any]:
    evidence = "\n".join(f"> {truncate(e, 200)}" for e in report.evidence[:5]) or "—"
    elements: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "lark_md", "content": f"**📌 Summary**\n{report.summary or '—'}"}},
        {"tag": "div", "text": {"tag": "lark_md", "content": f"**🎯 Why it matters**\n{report.why_it_matters or '—'}"}},
        {"tag": "div", "text": {"tag": "lark_md", "content": f"**⚡ Recommended action**\n{report.recommended_action or '—'}"}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": f"**🔎 Evidence**\n{evidence}"}},
    ]
    if report.source_url.startswith(("http://", "https://")):
        elements.append({
            "tag": "action",
            "actions": [{
                "tag": "button",
                "text": {"tag": "plain_text", "content": "Open source ↗"},
                "url": report.source_url,
                "type": "primary",
            }],
        })
    elements.append({
        "tag": "note",
        "elements": [{
            "tag": "plain_text",
            "content": f"Watchhound · {_watch_line(watch)} · {report.mode} judge · {report.tokens_used} tokens",
        }],
    })
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True, "enable_forward": True},
            "header": {
                "template": FEISHU_TEMPLATE[report.urgency],
                "title": {"tag": "plain_text", "content": truncate(f"{_label(report)} {report.title}", 120)},
            },
            "elements": elements,
        },
    }


def build_dingtalk_markdown(report: IntelReport, watch: WatchSpec | None = None) -> dict[str, Any]:
    evidence = "\n".join(f"> {truncate(e, 200)}\n" for e in report.evidence[:5])
    link = f"\n\n[Open source ↗]({report.source_url})" if report.source_url.startswith("http") else ""
    text = (
        f"### {_label(report)} {report.title}\n\n"
        f"**Watch**: {_watch_line(watch)}\n\n"
        f"**📌 Summary**: {report.summary}\n\n"
        f"**🎯 Why it matters**: {report.why_it_matters}\n\n"
        f"**⚡ Action**: {report.recommended_action}\n\n"
        f"{evidence}{link}"
    )
    return {
        "msgtype": "markdown",
        "markdown": {"title": truncate(f"{_label(report)} {report.title}", 60), "text": text},
    }


def _slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_slack_blocks(report: IntelReport, watch: WatchSpec | None = None) -> dict[str, Any]:
    fields = [
        {"type": "mrkdwn", "text": f"*Urgency*\n{_label(report)}"},
        {"type": "mrkdwn", "text": f"*Watch*\n{_slack_escape(_watch_line(watch))}"},
    ]
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": truncate(f"{URGENCY_EMOJI[report.urgency]} {report.title}", 150), "emoji": True}},
        {"type": "section", "fields": fields},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*📌 Summary*\n{_slack_escape(report.summary)}"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*🎯 Why it matters*\n{_slack_escape(report.why_it_matters)}"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*⚡ Recommended action*\n{_slack_escape(report.recommended_action)}"}},
    ]
    if report.evidence:
        quotes = "\n".join(f"> {_slack_escape(truncate(e, 200))}" for e in report.evidence[:5])
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"*🔎 Evidence*\n{quotes}"}})
    if report.source_url.startswith("http"):
        blocks.append({
            "type": "actions",
            "elements": [{"type": "button", "text": {"type": "plain_text", "text": "Open source ↗"}, "url": report.source_url}],
        })
    blocks.append({
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": f"Watchhound · {report.mode} judge · {report.tokens_used} tokens"}],
    })
    return {"text": f"{_label(report)} {report.title}", "blocks": blocks}


def build_discord_embed(report: IntelReport, watch: WatchSpec | None = None) -> dict[str, Any]:
    fields = [
        {"name": "🎯 Why it matters", "value": truncate(report.why_it_matters or "—", 1000), "inline": False},
        {"name": "⚡ Recommended action", "value": truncate(report.recommended_action or "—", 1000), "inline": False},
    ]
    if report.evidence:
        fields.append({
            "name": "🔎 Evidence",
            "value": truncate("\n".join(f"> {truncate(e, 200)}" for e in report.evidence[:5]), 1000),
            "inline": False,
        })
    embed: dict[str, Any] = {
        "title": truncate(f"{_label(report)} {report.title}", 256),
        "description": truncate(report.summary or "—", 2000),
        "color": DISCORD_COLOR[report.urgency],
        "fields": fields,
        "footer": {"text": f"Watchhound · {_watch_line(watch)} · {report.mode} judge"},
        "timestamp": to_iso(utcnow()),
    }
    if report.source_url.startswith("http"):
        embed["url"] = report.source_url
    return {"username": "Watchhound", "embeds": [embed]}


def build_telegram_message(report: IntelReport, watch: WatchSpec | None, chat_id: str) -> dict[str, Any]:
    e = html.escape
    lines = [
        f"<b>{e(_label(report))} {e(report.title)}</b>",
        f"<i>{e(_watch_line(watch))}</i>",
        "",
        f"<b>📌 Summary</b>\n{e(report.summary)}",
        "",
        f"<b>🎯 Why it matters</b>\n{e(report.why_it_matters)}",
        "",
        f"<b>⚡ Action</b>\n{e(report.recommended_action)}",
    ]
    if report.evidence:
        lines += ["", "<b>🔎 Evidence</b>"]
        lines += [f"<blockquote>{e(truncate(q, 200))}</blockquote>" for q in report.evidence[:5]]
    if report.source_url.startswith("http"):
        lines += ["", f'<a href="{e(report.source_url, quote=True)}">Open source ↗</a>']
    return {
        "chat_id": chat_id,
        "text": truncate("\n".join(lines), 4000),
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }


def build_generic_payload(report: IntelReport, watch: WatchSpec | None = None) -> dict[str, Any]:
    return {
        "event": "watchhound.alert",
        "sent_at": to_iso(utcnow()),
        "watch": {"id": watch.id, "name": watch.name, "tags": watch.tags} if watch else None,
        "report": report.model_dump(mode="json"),
    }


# ------------------------------------------------------------------- signing
def _feishu_sign(secret: str) -> tuple[str, str]:
    timestamp = str(int(time.time()))
    key = f"{timestamp}\n{secret}".encode()
    sign = base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode()
    return timestamp, sign


def _dingtalk_signed_url(url: str, secret: str) -> str:
    timestamp = str(int(time.time() * 1000))
    string_to_sign = f"{timestamp}\n{secret}".encode()
    digest = hmac.new(secret.encode(), string_to_sign, hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}timestamp={timestamp}&sign={sign}"


WEBHOOK_CHANNELS = ("feishu", "dingtalk", "slack", "discord", "telegram", "webhook")


class WebhookNotifier:
    """Delivers reports to chat platforms. Secrets never appear in errors."""

    def __init__(self, channels: ChannelConfig, *, client: httpx.AsyncClient | None = None, timeout: float = 15.0) -> None:
        self.channels = channels
        self._client = client
        self.timeout = timeout

    def is_configured(self, channel: str) -> bool:
        c = self.channels
        return {
            "feishu": bool(c.feishu_webhook_url),
            "dingtalk": bool(c.dingtalk_webhook_url),
            "slack": bool(c.slack_webhook_url),
            "discord": bool(c.discord_webhook_url),
            "telegram": bool(c.telegram_bot_token and c.telegram_chat_id),
            "webhook": bool(c.generic_webhook_url),
        }.get(channel, False)

    def build_request(self, channel: str, report: IntelReport, watch: WatchSpec | None) -> tuple[str, dict[str, Any]]:
        c = self.channels
        if channel == "feishu":
            payload = build_feishu_card(report, watch)
            if c.feishu_secret:
                ts, sign = _feishu_sign(c.feishu_secret)
                payload = {"timestamp": ts, "sign": sign, **payload}
            return str(c.feishu_webhook_url), payload
        if channel == "dingtalk":
            url = str(c.dingtalk_webhook_url)
            if c.dingtalk_secret:
                url = _dingtalk_signed_url(url, c.dingtalk_secret)
            return url, build_dingtalk_markdown(report, watch)
        if channel == "slack":
            return str(c.slack_webhook_url), build_slack_blocks(report, watch)
        if channel == "discord":
            return str(c.discord_webhook_url), build_discord_embed(report, watch)
        if channel == "telegram":
            url = f"https://api.telegram.org/bot{c.telegram_bot_token}/sendMessage"
            return url, build_telegram_message(report, watch, str(c.telegram_chat_id))
        if channel == "webhook":
            return str(c.generic_webhook_url), build_generic_payload(report, watch)
        raise NotifyError(f"Unknown webhook channel {channel!r}")

    async def _post(self, url: str, payload: dict[str, Any]) -> httpx.Response:
        if self._client is not None:
            return await self._client.post(url, json=payload, timeout=self.timeout)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            return await client.post(url, json=payload)

    async def send(self, channel: str, report: IntelReport, watch: WatchSpec | None = None) -> str:
        if not self.is_configured(channel):
            return "skipped: not configured"
        url, payload = self.build_request(channel, report, watch)
        try:
            resp = await self._post(url, payload)
        except httpx.HTTPError as exc:
            raise NotifyError(f"{channel}: {type(exc).__name__}") from None
        if resp.status_code >= 400:
            raise NotifyError(f"{channel}: HTTP {resp.status_code} {truncate(resp.text, 160)}")
        checker = _RESPONSE_CHECKS.get(channel)
        if checker:
            checker(resp)
        return "ok"


def _check_feishu(resp: httpx.Response) -> None:
    try:
        data = resp.json()
    except ValueError:
        return
    code = data.get("code", data.get("StatusCode", 0))
    if code not in (0, None):
        raise NotifyError(f"feishu: code {code} {data.get('msg') or data.get('StatusMessage')}")


def _check_dingtalk(resp: httpx.Response) -> None:
    try:
        data = resp.json()
    except ValueError:
        return
    if data.get("errcode", 0) != 0:
        raise NotifyError(f"dingtalk: errcode {data.get('errcode')} {data.get('errmsg')}")


def _check_telegram(resp: httpx.Response) -> None:
    try:
        data = resp.json()
    except ValueError:
        return
    if not data.get("ok", True):
        raise NotifyError(f"telegram: {data.get('description')}")


_RESPONSE_CHECKS: dict[str, Callable[[httpx.Response], None]] = {
    "feishu": _check_feishu,
    "dingtalk": _check_dingtalk,
    "telegram": _check_telegram,
}
