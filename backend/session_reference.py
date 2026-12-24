"""Generate unpredictable public references for future demo sessions."""

import secrets


def generate_session_reference() -> str:
    """Return a new bearer reference without logging or persisting it."""
    return secrets.token_urlsafe(32)