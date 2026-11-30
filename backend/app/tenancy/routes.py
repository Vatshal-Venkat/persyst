from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import DB, AdminPrincipal, CurrentPrincipal
from app.audit import service as audit
from app.identity.schemas import TenantOut, TenantUpdateIn

router = APIRouter(prefix="/tenant", tags=["tenant"])


@router.get("")
async def get_tenant(principal: CurrentPrincipal) -> TenantOut:
    return TenantOut.of(principal.tenant.name, principal.tenant.tenant_code)


@router.patch("")
async def update_tenant(
    data: TenantUpdateIn, principal: AdminPrincipal, request: Request, db: DB
) -> TenantOut:
    """Rename the company. The Tenant ID never changes."""
    tenant = principal.tenant
    if data.name != tenant.name:
        audit.record(
            db,
            tenant_id=tenant.id,
            action="tenant.renamed",
            actor_id=principal.user.id,
            target_type="tenant",
            target_id=tenant.id,
            details={"from": tenant.name, "to": data.name},
            request=request,
        )
        tenant.name = data.name
        await db.commit()
    return TenantOut.of(tenant.name, tenant.tenant_code)
