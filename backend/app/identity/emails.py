"""Plain-text email templates for identity flows."""

from __future__ import annotations

from app.core.email import Email
from app.tenancy.codes import format_tenant_code


def welcome(to: str, full_name: str, company: str, code: str, app_url: str) -> Email:
    return Email(
        to=to,
        subject=f"Your Persyst Tenant ID for {company}",
        body=(
            f"Hi {full_name},\n\n"
            f"{company} is set up on Persyst.\n\n"
            f"Tenant ID: {format_tenant_code(code)}\n\n"
            "You'll need this Tenant ID, your username and your password to sign in. "
            "Share the Tenant ID with teammates you invite.\n\n"
            f"Sign in: {app_url}/login\n"
        ),
    )


def invitation(to: str, company: str, code: str, inviter: str, link: str, hours: int) -> Email:
    return Email(
        to=to,
        subject=f"{inviter} invited you to {company} on Persyst",
        body=(
            f"{inviter} invited you to join {company} on Persyst.\n\n"
            f"Accept the invitation (valid for {hours} hours):\n{link}\n\n"
            f"Your company's Tenant ID is {format_tenant_code(code)}. You'll use it to sign in.\n"
        ),
    )


def password_reset(to: str, company: str, link: str, minutes: int) -> Email:
    return Email(
        to=to,
        subject="Reset your Persyst password",
        body=(
            f"Someone asked to reset the password for your {company} account on Persyst.\n\n"
            f"Reset it here (valid for {minutes} minutes):\n{link}\n\n"
            "If this wasn't you, you can ignore this email.\n"
        ),
    )


def tenant_ids(to: str, tenants: list[tuple[str, str]], app_url: str) -> Email:
    lines = "\n".join(f"  {format_tenant_code(code)}  {name}" for code, name in tenants)
    return Email(
        to=to,
        subject="Your Persyst Tenant ID",
        body=(
            "This email address is linked to the following Persyst companies:\n\n"
            f"{lines}\n\n"
            f"Sign in: {app_url}/login\n"
        ),
    )
