from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.identity.models import User
from app.tenancy.models import Tenant


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. The tenant always comes from here, never from input."""

    user: User
    tenant: Tenant
    session_id: uuid.UUID
    via_cookie: bool

    @property
    def tenant_id(self) -> uuid.UUID:
        return self.tenant.id

    @property
    def is_admin(self) -> bool:
        return self.user.role == "admin"
