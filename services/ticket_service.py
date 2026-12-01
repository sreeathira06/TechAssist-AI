"""Support ticket generation.

A ticket is built from the analysis Gemini already produced during the chat,
so no extra AI call is needed. The finished ticket is saved through the
TicketStore (JSON file today, database later).
"""

import re
from datetime import datetime

from .errors import ServiceError

TICKET_ID_PATTERN = re.compile(r"^TKT-\d{8}-\d{3,}$")
VALID_STATUSES = ("Open", "In Progress", "Resolved", "Closed")
_STATUS_LOOKUP = {status.lower(): status for status in VALID_STATUSES}


class TicketService:
    def __init__(self, store, chat_service):
        self.store = store
        self.chat = chat_service

    def create_ticket(self, session_id):
        """Create a ticket for this conversation. Returns (ticket, created_new)."""
        snapshot = self.chat.get_snapshot(session_id)
        technical = [a for a in (snapshot or {}).get("analyses", []) if a.get("is_technical_issue")]
        if not technical:
            raise ServiceError(
                "Describe a technical problem to TechAssist first, then generate a ticket.",
                400,
                "no_issue",
            )

        # Double-click protection: same conversation, nothing new since the last ticket.
        previous = snapshot["ticket"]
        if previous and previous["turns"] == snapshot["turns"]:
            existing = self.store.get_ticket(previous["ticket_id"])
            if existing:
                return existing, False

        latest = technical[-1]  # the most recent analysis uses the whole conversation

        # Every step the assistant suggested, without duplicates, in the order given.
        steps = []
        for analysis in technical:
            for step in analysis.get("troubleshooting_steps", []):
                if step not in steps:
                    steps.append(step)
        if not steps:
            steps = ["No troubleshooting steps were given before this ticket was created."]

        first_message = snapshot["user_messages"][0] if snapshot["user_messages"] else ""
        ticket = {
            "issue_description": latest.get("issue_summary") or first_message[:300],
            "category": latest["category"],
            "priority": latest["priority"],
            "priority_reason": latest.get("priority_reason", ""),
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "troubleshooting_steps_attempted": steps,
            "suggested_next_action": latest.get("suggested_next_action")
            or "A support technician should review this ticket.",
            "escalation_reason": latest.get("escalation_reason", ""),
            "status": "Open",
            "user_messages": [m[:500] for m in snapshot["user_messages"][-10:]],
        }
        saved = self.store.add_ticket(ticket)
        self.chat.link_ticket(session_id, saved["ticket_id"], snapshot["turns"])
        return saved, True

    def list_tickets(self):
        return self.store.list_tickets()

    @staticmethod
    def _check_ticket_id(ticket_id):
        if not isinstance(ticket_id, str) or not TICKET_ID_PATTERN.match(ticket_id):
            raise ServiceError("Invalid ticket ID.", 400, "invalid_ticket_id")

    def get_ticket(self, ticket_id):
        self._check_ticket_id(ticket_id)
        ticket = self.store.get_ticket(ticket_id)
        if ticket is None:
            raise ServiceError("Ticket not found.", 404, "ticket_not_found")
        return ticket

    def update_status(self, ticket_id, status):
        """Change a ticket's status (Open, In Progress, Resolved, or Closed)."""
        self._check_ticket_id(ticket_id)
        if not isinstance(status, str) or not status.strip():
            raise ServiceError(
                "Choose a valid status: {}.".format(", ".join(VALID_STATUSES)),
                400,
                "invalid_status",
            )
        normalized = _STATUS_LOOKUP.get(" ".join(status.split()).lower())
        if not normalized:
            raise ServiceError(
                "Invalid status. Allowed values: {}.".format(", ".join(VALID_STATUSES)),
                400,
                "invalid_status",
            )
        updated = self.store.update_ticket(
            ticket_id,
            {
                "status": normalized,
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            },
        )
        if updated is None:
            raise ServiceError("Ticket not found.", 404, "ticket_not_found")
        return updated
