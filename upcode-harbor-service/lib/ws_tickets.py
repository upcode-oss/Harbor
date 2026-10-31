"""
Short-lived one-time WebSocket authentication tickets.

Browsers cannot attach custom headers or reliably send cookies on cross-origin
WebSocket upgrades.  The expected flow is:

  1. Client calls GET /auth/ws-ticket (normal HTTP, carries the auth cookie).
  2. Server issues a UUID ticket valid for WS_TICKET_TTL_SECONDS seconds.
  3. Client opens the WebSocket with ?token=<ticket> in the URL.
  4. WS handler calls consume_ticket(); on success the ticket is deleted.
"""

import uuid
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from lib.session_tokens import verify_session_token

WS_TICKET_TTL_SECONDS = 30
# Hard cap on live tickets across all IPs — prevents memory exhaustion
# if the rate limiter is bypassed (e.g. via many source IPs).
_MAX_LIVE_TICKETS = 500

@dataclass(frozen=True)
class Ticket:
    username: str
    expires: datetime
    purpose: str
    resource: str
    session_token: str | None


_tickets: dict[str, Ticket] = {}
_lock = threading.Lock()


def create_ticket(username: str, *, purpose: str = "shell", resource: str = "", session_token: str | None = None) -> str:
    """Create and store a new ticket; return the ticket string."""
    if purpose not in {"shell", "container", "vnc"} or not username:
        raise ValueError("Invalid ticket purpose or user")
    if purpose != "shell" and not resource:
        raise ValueError("A console ticket requires a resource")
    ticket = str(uuid.uuid4())
    expiry = datetime.utcnow() + timedelta(seconds=WS_TICKET_TTL_SECONDS)
    with _lock:
        _prune()
        if len(_tickets) >= _MAX_LIVE_TICKETS:
            raise RuntimeError("ticket store full — try again shortly")
        _tickets[ticket] = Ticket(username, expiry, purpose, resource, session_token)
    return ticket


def consume_ticket(ticket: str, *, purpose: str = "shell", resource: str = "") -> str | None:
    """Validate and delete a ticket.  Returns username on success, None on failure."""
    with _lock:
        entry = _tickets.pop(ticket, None)
    if entry is None:
        return None
    if datetime.utcnow() > entry.expires or (entry.purpose, entry.resource) != (purpose, resource):
        return None
    if entry.session_token and verify_session_token(entry.session_token) != entry.username:
        return None
    return entry.username


def _prune():
    """Remove expired tickets (call while holding _lock)."""
    now = datetime.utcnow()
    expired = [key for key, entry in _tickets.items() if entry.expires < now]
    for k in expired:
        del _tickets[k]
