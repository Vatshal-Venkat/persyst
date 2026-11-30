"""Import every model so Base.metadata is complete (used by Alembic and tests)."""

from app.audit.models import AuditEvent
from app.db.base import Base
from app.identity.models import AuthSession, Invitation, PasswordReset, User
from app.tenancy.models import Tenant

__all__ = ["AuditEvent", "AuthSession", "Base", "Invitation", "PasswordReset", "Tenant", "User"]
