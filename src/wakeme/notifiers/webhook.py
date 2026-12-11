"""Chat/webhook notifiers with real, platform-native payloads.

Feishu/Lark interactive card · DingTalk markdown · Slack Block Kit · Discord embed ·
Telegram Bot API (HTML) · generic JSON webhook · ntfy · Bark · ServerChan (Server酱 → WeChat).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import re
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
    "build_ntfy_message",
    "build_bark_payload",
    "build_serverchan_payload",
    "bark_endpoint",
    "serverchan_endpoint",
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
    return f"{watch.name} (#{watch.id})" if watch else "WakeMe"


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
            "content": f"WakeMe · {_watch_line(watch)} · {report.mode} judge · {report.tokens_used} tokens",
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
        "elements": [{"type": "mrkdwn", "text": f"WakeMe · {report.mode} judge · {report.tokens_used} tokens"}],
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
        "footer": {"text": f"WakeMe · {_watch_line(watch)} · {report.mode} judge"},
        "timestamp": to_iso(utcnow()),
    }
    if report.source_url.startswith("http"):
        embed["url"] = report.source_url
    return {"username": "WakeMe", "embeds": [embed]}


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
        "event": "wakeme.alert",
        "sent_at": to_iso(utcnow()),
        "watch": {"id": watch.id, "name": watch.name, "tags": watch.tags} if watch else None,
        "report": report.model_dump(mode="json"),
    }


#: ntfy priorities: 5 bypasses Do Not Disturb on most phones, 3 is the default, 2 makes no sound.
NTFY_PRIORITY = {
    Urgency.CRITICAL: "5", Urgency.HIGH: "4", Urgency.MEDIUM: "3", Urgency.LOW: "2", Urgency.NONE: "1",
}
NTFY_TAG = {
    Urgency.CRITICAL: "rotating_light", Urgency.HIGH: "fire", Urgency.MEDIUM: "warning",
    Urgency.LOW: "information_source", Urgency.NONE: "bell",
}
NTFY_BODY_BYTES = 3800  # ntfy turns messages above 4096 bytes into a file attachment
SERVERCHAN_TITLE_CHARS = 32


def _header_text(text: str) -> str:
    """Text as an HTTP header value: RFC 2047 when it is not plain ASCII (ntfy decodes it)."""
    text = re.sub(r"[\s\x00-\x1f\x7f]+", " ", text).strip()
    if text.isascii():
        return text
    return f"=?UTF-8?B?{base64.b64encode(text.encode()).decode()}?="


def _plain_body(report: IntelReport, watch: WatchSpec | None) -> str:
    parts = [report.summary]
    if report.why_it_matters:
        parts.append(f"🎯 {report.why_it_matters}")
    if report.recommended_action:
        parts.append(f"⚡ {report.recommended_action}")
    parts.append(_watch_line(watch))
    return "\n\n".join(p for p in parts if p)


def build_ntfy_message(report: IntelReport, watch: WatchSpec | None = None) -> dict[str, Any]:
    """``{"headers": …, "body": …}`` — ntfy takes plain text, with everything else in headers."""
    headers = {
        "Title": _header_text(truncate(report.title, 120)),
        "Priority": NTFY_PRIORITY[report.urgency],
        "Tags": NTFY_TAG[report.urgency],
    }
    if report.source_url.startswith(("http://", "https://")) and report.source_url.isascii():
        headers["Click"] = _header_text(report.source_url)
    body = _plain_body(report, watch).encode()[:NTFY_BODY_BYTES].decode(errors="ignore")
    return {"headers": headers, "body": body}


def build_bark_payload(report: IntelReport, watch: WatchSpec | None = None) -> dict[str, Any]:
    payload = {
        "title": truncate(f"{URGENCY_EMOJI[report.urgency]} {report.title}", 120),
        "body": truncate(_plain_body(report, watch), 1000),  # APNs caps the whole push at 4 kB
        "group": "WakeMe",
    }
    if report.source_url.startswith(("http://", "https://")):
        payload["url"] = report.source_url
    return payload


def build_serverchan_payload(report: IntelReport, watch: WatchSpec | None = None) -> dict[str, Any]:
    quotes = "\n>\n".join(f"> {truncate(e, 200)}" for e in report.evidence[:5])
    link = f"[Open source ↗]({report.source_url})" if report.source_url.startswith("http") else ""
    sections = [
        f"**{_label(report)} {report.title}**",
        report.summary,
        f"**🎯 Why it matters**: {report.why_it_matters}" if report.why_it_matters else "",
        f"**⚡ Action**: {report.recommended_action}" if report.recommended_action else "",
        quotes, link, _watch_line(watch),
    ]
    return {
        "title": truncate(f"{URGENCY_EMOJI[report.urgency]} {report.title}", SERVERCHAN_TITLE_CHARS),
        "desp": "\n\n".join(s for s in sections if s),
    }


# ----------------------------------------------------------------- endpoints
def bark_endpoint(url: str) -> str:
    """The push URL for a pasted Bark link.

    The app offers examples such as ``https://api.day.app/<key>/Title/Body?icon=…``; on the official
    server only the first path segment is the device key. Self-hosted servers may live under a path.
    """
    parts = urllib.parse.urlsplit(url.strip())
    path = parts.path.strip("/")
    if parts.hostname == "api.day.app":
        path = path.split("/", 1)[0]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, f"/{path}", "", ""))


def serverchan_endpoint(sendkey: str) -> str:
    """Classic ``SCT…`` keys go to sctapi.ftqq.com; v3 ``sctp<uid>t…`` keys to the user's own host."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", sendkey):
        raise NotifyError("serverchan: the SendKey looks wrong — copy just the key (SCT… or sctp…)")
    match = re.match(r"sctp(\d+)t", sendkey)
    if match:
        return f"https://{match.group(1)}.push.ft07.com/send/{sendkey}.send"
    return f"https://sctapi.ftqq.com/{sendkey}.send"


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


WEBHOOK_CHANNELS = ("feishu", "dingtalk", "slack", "discord", "telegram", "webhook", "ntfy", "bark", "serverchan")


class WebhookNotifier:
    """Delivers reports to chat platforms. Secrets never appear in errors."""

    def __init__(self, channels: ChannelConfig, *, client: httpx.AsyncClient | None = None, timeout: float = 15.0) -> None:
        self.channels = channels
        self._client = client
        self.timeout = timeout

    def is_configured(self, channel: str) -> bool:
        return channel in WEBHOOK_CHANNELS and self.channels.is_configured(channel)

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
        if channel == "ntfy":
            topic = urllib.parse.quote(str(c.ntfy_topic), safe="")
            return f"{c.ntfy_server.rstrip('/')}/{topic}", build_ntfy_message(report, watch)
        if channel == "bark":
            return bark_endpoint(str(c.bark_url)), build_bark_payload(report, watch)
        if channel == "serverchan":
            return serverchan_endpoint(str(c.serverchan_sendkey)), build_serverchan_payload(report, watch)
        raise NotifyError(f"Unknown webhook channel {channel!r}")

    async def _post(self, channel: str, url: str, payload: dict[str, Any]) -> httpx.Response:
        body: dict[str, Any] = {"json": payload}
        if channel == "ntfy":
            headers = dict(payload["headers"])
            if self.channels.ntfy_token:
                headers["Authorization"] = f"Bearer {self.channels.ntfy_token}"
            body = {"content": payload["body"].encode(), "headers": headers}
        if self._client is not None:
            return await self._client.post(url, timeout=self.timeout, **body)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            return await client.post(url, **body)

    def _scrub(self, text: str) -> str:
        """Push services echo keys and topics back in errors; those end up in logs and the database."""
        c = self.channels
        secrets = [c.ntfy_topic, c.ntfy_token, c.serverchan_sendkey, c.bark_url]
        if c.bark_url:
            secrets.append(bark_endpoint(c.bark_url).rsplit("/", 1)[-1])
        for secret in sorted(filter(None, secrets), key=len, reverse=True):
            # A very short topic is only replaced as a whole word, or "t" would garble the rest of the message.
            edge = r"(?:(?<!\w){}(?!\w))" if len(secret) < 6 else "{}"
            text = re.sub(edge.format(re.escape(secret)), "••••••", text)
        return text

    async def send(self, channel: str, report: IntelReport, watch: WatchSpec | None = None) -> str:
        if not self.is_configured(channel):
            return "skipped: not configured"
        url, payload = self.build_request(channel, report, watch)
        try:
            resp = await self._post(channel, url, payload)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise NotifyError(f"{channel}: {type(exc).__name__}") from None
        try:
            if resp.status_code >= 300:  # a redirect means nothing was delivered
                raise NotifyError(f"{channel}: HTTP {resp.status_code} {truncate(resp.text, 160)}")
            checker = _RESPONSE_CHECKS.get(channel)
            if checker:
                checker(resp)
        except NotifyError as exc:
            raise NotifyError(self._scrub(str(exc))) from None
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


def _check_code(channel: str, ok: int) -> Callable[[httpx.Response], None]:
    def check(resp: httpx.Response) -> None:
        try:
            data = resp.json()
        except ValueError:
            return
        if isinstance(data, dict) and data.get("code", ok) != ok:
            raise NotifyError(f"{channel}: code {data['code']} {truncate(str(data.get('message') or ''), 160)}")
    return check


_RESPONSE_CHECKS: dict[str, Callable[[httpx.Response], None]] = {
    "feishu": _check_feishu,
    "dingtalk": _check_dingtalk,
    "telegram": _check_telegram,
    "bark": _check_code("bark", 200),
    "serverchan": _check_code("serverchan", 0),
}
