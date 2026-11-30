"""Notifications to the Persyst team (Slack webhook and/or email).

Messages carry tenant name and Tenant ID only, never tenant data.
"""

from __future__ import annotations

import httpx
import structlog

from app.core.config import Settings
from app.core.email import Email, EmailSender

log = structlog.get_logger(__name__)


class TeamNotifier:
    def __init__(self, settings: Settings, email: EmailSender) -> None:
        self.settings = settings
        self.email = email

    async def notify(self, title: str, lines: list[str]) -> None:
        text = "\n".join([f"*{title}*", *lines])
        delivered = False
        webhook = self.settings.notify_slack_webhook_url
        if webhook is not None:
            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.post(webhook.get_secret_value(), json={"text": text})
                    resp.raise_for_status()
                delivered = True
            except httpx.HTTPError as exc:
                log.warning("team_notify.slack_failed", error_type=type(exc).__name__)
        if self.settings.platform_team_email:
            await self.email.send(
                Email(to=self.settings.platform_team_email, subject=title, body="\n".join(lines))
            )
            delivered = True
        if not delivered:
            log.info("team_notify", title=title, detail=" | ".join(lines))
