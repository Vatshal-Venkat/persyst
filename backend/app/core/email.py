"""Outbound email. Console in dev, in-memory outbox in tests, SES in prod (not yet wired)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import structlog

from app.core.config import Settings

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    body: str


class EmailSender(Protocol):
    async def send(self, email: Email) -> None: ...


class ConsoleEmailSender:
    """Dev only: prints the full email (including links with tokens) to stdout."""

    def __init__(self, show_body: bool) -> None:
        self.show_body = show_body

    async def send(self, email: Email) -> None:
        log.info("email.sent", to=email.to, subject=email.subject)
        if self.show_body:
            print(f"\n----- EMAIL to {email.to}: {email.subject}\n{email.body}\n-----\n")


@dataclass
class MemoryEmailSender:
    outbox: list[Email] = field(default_factory=list)

    async def send(self, email: Email) -> None:
        self.outbox.append(email)


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.email_backend == "memory":
        return MemoryEmailSender()
    if settings.email_backend == "console":
        return ConsoleEmailSender(show_body=settings.is_dev)
    raise NotImplementedError("SES email backend is not implemented yet")
