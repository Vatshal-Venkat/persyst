"""Database role names. The owner runs migrations (BYPASSRLS); the app role is subject to RLS."""

OWNER_ROLE = "persyst_owner"
APP_ROLE = "persyst_app"
# Platform admin console: no access to tenant tables; only metadata functions + its own tables.
PLATFORM_ROLE = "persyst_platform"
