from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update

from app.api.deps import DB, CurrentPrincipal
from app.core.errors import not_found
from app.db.base import utcnow
from app.notifications.models import Notification

router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    title: str
    body: str | None
    link: str | None
    read_at: datetime | None
    created_at: datetime


class NotificationsOut(BaseModel):
    unread: int
    items: list[NotificationOut]


@router.get("")
async def list_notifications(principal: CurrentPrincipal, db: DB) -> NotificationsOut:
    mine = Notification.user_id == principal.user.id
    items = await db.scalars(
        select(Notification).where(mine).order_by(Notification.created_at.desc()).limit(50)
    )
    unread = await db.scalar(
        select(func.count()).select_from(Notification).where(mine, Notification.read_at.is_(None))
    )
    return NotificationsOut(
        unread=int(unread or 0), items=[NotificationOut.model_validate(n) for n in items]
    )


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_read(notification_id: uuid.UUID, principal: CurrentPrincipal, db: DB) -> None:
    note = await db.get(Notification, notification_id)
    if note is None or note.user_id != principal.user.id:
        raise not_found("Notification")
    if note.read_at is None:
        note.read_at = utcnow()
    await db.commit()


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
async def mark_all_read(principal: CurrentPrincipal, db: DB) -> None:
    await db.execute(
        update(Notification)
        .where(Notification.user_id == principal.user.id, Notification.read_at.is_(None))
        .values(read_at=utcnow())
    )
    await db.commit()
