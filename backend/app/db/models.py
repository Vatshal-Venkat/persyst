"""Import every model so Base.metadata is complete (used by Alembic and tests)."""

from app.audit.models import AuditEvent
from app.chat.models import Conversation, LlmUsage, Message, ToolExecution
from app.connector_requests.models import ConnectorRequest, ConnectorRequestGroup
from app.db.base import Base
from app.identity.models import AuthSession, Invitation, PasswordReset, User
from app.notifications.models import Notification
from app.platform.models import PlatformAdmin
from app.sources.models import (
    DataSource,
    ExposureObject,
    SchemaSnapshotRow,
    SourceAccess,
    TenantKey,
)
from app.tenancy.models import Tenant

__all__ = [
    "AuditEvent",
    "AuthSession",
    "Base",
    "ConnectorRequest",
    "ConnectorRequestGroup",
    "Conversation",
    "DataSource",
    "ExposureObject",
    "Invitation",
    "LlmUsage",
    "Message",
    "Notification",
    "PasswordReset",
    "PlatformAdmin",
    "SchemaSnapshotRow",
    "SourceAccess",
    "Tenant",
    "TenantKey",
    "ToolExecution",
    "User",
]
