from fastapi import APIRouter

from app.api import health
from app.audit import routes as audit_routes
from app.identity import routes as identity_routes
from app.tenancy import routes as tenancy_routes

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(identity_routes.auth_router)
api_router.include_router(identity_routes.me_router)
api_router.include_router(identity_routes.users_router)
api_router.include_router(tenancy_routes.router)
api_router.include_router(audit_routes.router)
