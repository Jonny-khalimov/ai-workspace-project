"""Turn database rule violations into clear HTTP errors.

The rules live in the database (RLS, triggers, SECURITY DEFINER functions), so they hold
for every caller. The functions raise short codes like 'last_admin'; this maps each code to
an HTTP status and a message the UI can show.
"""

from typing import NoReturn

import psycopg
from fastapi import HTTPException, status

RULES: dict[str, tuple[int, str]] = {
    "general_team_protected": (status.HTTP_409_CONFLICT, "The General team can't be renamed or deleted."),
    "last_team": (status.HTTP_409_CONFLICT, "The last team can't be deleted."),
    "team_has_documents": (status.HTTP_409_CONFLICT, "Delete or move this team's documents first."),
    "team_org_immutable": (status.HTTP_409_CONFLICT, "A team can't move to another organization."),
    "last_admin": (status.HTTP_409_CONFLICT, "The organization needs at least one admin."),
    "member_not_found": (status.HTTP_404_NOT_FOUND, "Member not found."),
    "not_admin": (status.HTTP_403_FORBIDDEN, "Only admins can do this."),
    "invalid_role": (status.HTTP_422_UNPROCESSABLE_CONTENT, "Unknown role."),
    "invite_invalid": (status.HTTP_404_NOT_FOUND, "This invite link is not valid."),
    "invite_revoked": (status.HTTP_410_GONE, "This invite was revoked."),
    "invite_used": (status.HTTP_410_GONE, "This invite was already used."),
    "invite_expired": (status.HTTP_410_GONE, "This invite has expired."),
    "invite_other_org": (
        status.HTTP_409_CONFLICT,
        "This account already belongs to another company. Sign up with a different email to join.",
    ),
}


def raise_db_error(exc: psycopg.Error) -> NoReturn:
    """Re-raise a database error as an HTTPException with a code the frontend can map."""
    code = (exc.diag.message_primary or "").strip()
    if code in RULES:
        http_status, message = RULES[code]
        raise HTTPException(http_status, {"code": code, "message": message}) from exc
    if isinstance(exc, psycopg.errors.InsufficientPrivilege):
        raise HTTPException(status.HTTP_403_FORBIDDEN, {"code": "forbidden", "message": "Only admins can do this."}) from exc
    if isinstance(exc, psycopg.errors.UniqueViolation):
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "duplicate", "message": "That name is already used."}) from exc
    if isinstance(exc, psycopg.errors.CheckViolation):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, {"code": "invalid", "message": "Invalid value."}
        ) from exc
    raise exc
