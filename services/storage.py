"""Ticket storage.

`TicketStore` describes WHAT the rest of the app needs from storage.
`JsonTicketStore` is the first implementation (a plain JSON file).

To move to SQLite or PostgreSQL later, write a new class that implements the
same four methods and pass it to TicketService in app.py. Nothing else in the
project needs to change.
"""

import json
import logging
import os
import shutil
import tempfile
import threading
from datetime import datetime

from .errors import ServiceError

logger = logging.getLogger(__name__)


class TicketStore:
    """Interface every storage backend must follow."""

    def list_tickets(self):
        raise NotImplementedError

    def get_ticket(self, ticket_id):
        raise NotImplementedError

    def add_ticket(self, ticket):
        raise NotImplementedError

    def update_ticket(self, ticket_id, changes):
        raise NotImplementedError


class JsonTicketStore(TicketStore):
    """Stores tickets as a list inside one JSON file (data/tickets.json)."""

    def __init__(self, file_path):
        self.file_path = os.path.abspath(file_path)
        # A lock stops two requests from writing the file at the same time.
        self._lock = threading.RLock()
        os.makedirs(os.path.dirname(self.file_path), exist_ok=True)
        if not os.path.exists(self.file_path):
            self._write([])

    # ------------------------------------------------------------------ public

    def list_tickets(self):
        """Return all tickets, newest first."""
        with self._lock:
            return list(reversed(self._read()))

    def get_ticket(self, ticket_id):
        """Return one ticket, or None if it does not exist."""
        with self._lock:
            for ticket in self._read():
                if ticket.get("ticket_id") == ticket_id:
                    return ticket
        return None

    def add_ticket(self, ticket):
        """Save a new ticket and return it with a unique ticket_id added."""
        with self._lock:
            tickets = self._read()
            saved = {"ticket_id": self._next_id(tickets)}
            saved.update(ticket)
            tickets.append(saved)
            self._write(tickets)
            return saved

    def update_ticket(self, ticket_id, changes):
        """Change fields on an existing ticket (used later for status tracking)."""
        with self._lock:
            tickets = self._read()
            for ticket in tickets:
                if ticket.get("ticket_id") == ticket_id:
                    ticket.update(changes)
                    self._write(tickets)
                    return ticket
        return None

    # --------------------------------------------------------------- internals

    @staticmethod
    def _next_id(tickets):
        """IDs look like TKT-20261201-001 (date + running number for that day)."""
        prefix = "TKT-{:%Y%m%d}-".format(datetime.now())
        existing = {t.get("ticket_id") for t in tickets}
        number = sum(1 for t in existing if t and t.startswith(prefix)) + 1
        while "{}{:03d}".format(prefix, number) in existing:
            number += 1
        return "{}{:03d}".format(prefix, number)

    def _read(self):
        try:
            with open(self.file_path, "r", encoding="utf-8") as handle:
                content = handle.read()
        except FileNotFoundError:
            return []
        except OSError as exc:
            logger.error("Cannot read tickets file: %s", exc)
            raise ServiceError("The tickets file could not be read.", 500, "storage_error")

        if not content.strip():
            return []
        try:
            data = json.loads(content)
            if isinstance(data, list):
                return data
            raise ValueError("tickets.json must contain a list")
        except ValueError:
            # Corrupt file: keep a backup so nothing is lost, then start fresh.
            backup = "{}.corrupt-{:%Y%m%d%H%M%S}".format(self.file_path, datetime.now())
            try:
                shutil.copy(self.file_path, backup)
            except OSError:
                pass
            logger.error("tickets.json was invalid. Backup saved to %s", backup)
            self._write([])
            return []

    def _write(self, tickets):
        """Write to a temp file first, then swap it in, so a crash cannot leave half a file."""
        directory = os.path.dirname(self.file_path)
        try:
            with tempfile.NamedTemporaryFile(
                "w", dir=directory, suffix=".tmp", delete=False, encoding="utf-8"
            ) as tmp:
                json.dump(tickets, tmp, indent=2, ensure_ascii=False)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp_name = tmp.name
            os.replace(tmp_name, self.file_path)
        except OSError as exc:
            logger.error("Cannot write tickets file: %s", exc)
            raise ServiceError("The ticket could not be saved to disk.", 500, "storage_error")
