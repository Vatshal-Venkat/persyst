from fastapi import APIRouter

from app.api import health
from app.audit import routes as audit_routes
from app.chat import routes as chat_routes
from app.connector_requests import routes as request_routes
from app.files import routes as file_routes
from app.identity import routes as identity_routes
from app.notifications import routes as notification_routes
from app.platform import routes as platform_routes
from app.sources import routes as source_routes
from app.tenancy import routes as tenancy_routes

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(identity_routes.auth_router)
api_router.include_router(identity_routes.me_router)
api_router.include_router(identity_routes.users_router)
api_router.include_router(tenancy_routes.router)
api_router.include_router(audit_routes.router)
api_router.include_router(source_routes.catalog_router)
api_router.include_router(source_routes.router)
api_router.include_router(file_routes.router)
api_router.include_router(request_routes.router)
api_router.include_router(notification_routes.router)
api_router.include_router(chat_routes.router)
api_router.include_router(platform_routes.router)
