"""After publishing: refresh the site cache, post to the Telegram channel."""
from __future__ import annotations

import logging

from .config import settings
from .net import client

log = logging.getLogger("onnka.publish")


def revalidate(tags: list[str] | None = None) -> None:
    if not settings.revalidate_secret or settings.dry_run:
        return
    try:
        client.post(f"{settings.site_url}/api/revalidate", json={"tags": tags or ["content"]}, headers={"Authorization": f"Bearer {settings.revalidate_secret}"}, timeout=15)
    except Exception as e:  # noqa: BLE001
        log.warning("revalidate failed: %s", e)


def telegram(text: str, chat_id: str | int | None = None, preview: bool = True) -> bool:
    """Sends a message with the Telegram Bot API (free). chat_id defaults to the public channel."""
    target = chat_id or settings.telegram_channel
    if not settings.telegram_token or not target or settings.dry_run:
        return False
    r = client.post(
        f"https://api.telegram.org/bot{settings.telegram_token}/sendMessage",
        json={"chat_id": target, "text": text, "parse_mode": "HTML", "link_preview_options": {"is_disabled": not preview}},
        timeout=15,
    )
    if r.status_code >= 400:
        log.warning("telegram %s: %s", r.status_code, r.text[:200])
    return r.status_code < 400


def html_escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
