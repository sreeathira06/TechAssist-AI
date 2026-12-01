"""Chat logic: keeps the conversation memory for each browser session.

Conversations live in server memory (a Python dictionary), so they disappear
when the server restarts. That is fine for a first version. Later you can swap
this for a database table without touching the routes.
"""

import json
import re
import threading
from collections import OrderedDict
from datetime import datetime

from .errors import ServiceError

SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
MAX_MESSAGE_CHARS = 2000
MAX_CONVERSATIONS = 200       # oldest conversations are dropped beyond this
MAX_HISTORY_MESSAGES = 20     # how many past messages are sent to Gemini

# Things that look like secrets are replaced before reaching Gemini or the ticket file.
_SECRET_WITH_LABEL = re.compile(
    r"\b(password|passcode|passwd|pwd|pin|otp|cvv|one[- ]time (?:password|code)|"
    r"verification code|security code)\b(\s*(?:is|=|:)\s*)(\S+)",
    re.IGNORECASE,
)
_API_KEY_LIKE = re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9]{20,})\b")


def redact_secrets(text):
    """Return (clean_text, found_secret).

    "my password is wrong" is kept (it is not a secret), but
    "my password is Hunter2!" becomes "my password is [REDACTED]".
    """
    found = False

    def _replace(match):
        nonlocal found
        value = match.group(3)
        # A real secret usually contains a digit or symbol.
        if any(ch.isdigit() or not ch.isalnum() for ch in value.strip(".,;!?")):
            found = True
            return match.group(1) + match.group(2) + "[REDACTED]"
        return match.group(0)

    cleaned = _SECRET_WITH_LABEL.sub(_replace, text)
    if _API_KEY_LIKE.search(cleaned):
        cleaned = _API_KEY_LIKE.sub("[REDACTED]", cleaned)
        found = True
    return cleaned, found


class ChatService:
    def __init__(self, ai_service):
        self.ai = ai_service  # GeminiService, DemoService, or None
        self._lock = threading.RLock()
        self._conversations = OrderedDict()

    # ------------------------------------------------------------------ public

    def send_message(self, session_id, message):
        """Handle one user message and return {"analysis": ..., "warnings": [...]}."""
        self._check_session_id(session_id)
        if not isinstance(message, str) or not message.strip():
            raise ServiceError("Please type a message before sending.", 400, "empty_message")
        message = message.strip()
        if len(message) > MAX_MESSAGE_CHARS:
            raise ServiceError(
                "Your message is too long. Please keep it under {} characters.".format(MAX_MESSAGE_CHARS),
                400,
                "message_too_long",
            )
        if self.ai is None:
            raise ServiceError(
                "The AI is not configured. Add GEMINI_API_KEY to your .env file and restart the server.",
                503,
                "ai_not_configured",
            )

        clean_message, found_secret = redact_secrets(message)
        warnings = []
        if found_secret:
            warnings.append(
                "Your message looked like it contained a password, code or key, so it was hidden. "
                "Never share these with anyone, including TechAssist AI."
            )

        with self._lock:
            conversation = self._get_or_create(session_id)
            history = list(conversation["history"][-MAX_HISTORY_MESSAGES:])

        # The (slow) AI call happens outside the lock.
        analysis = self.ai.analyze(history, clean_message)

        with self._lock:
            conversation = self._get_or_create(session_id)
            conversation["history"].append({"role": "user", "text": clean_message})
            # Store the AI turn as JSON so Gemini keeps using the same format.
            conversation["history"].append({"role": "model", "text": json.dumps(analysis)})
            conversation["user_messages"].append(clean_message)
            conversation["analyses"].append(analysis)
            conversation["turns"] += 1

        return {"analysis": analysis, "warnings": warnings}

    def reset(self, session_id):
        self._check_session_id(session_id)
        with self._lock:
            self._conversations.pop(session_id, None)

    def get_snapshot(self, session_id):
        """Return a copy of the conversation data (or None) for ticket generation."""
        self._check_session_id(session_id)
        with self._lock:
            conversation = self._conversations.get(session_id)
            if conversation is None:
                return None
            return {
                "analyses": list(conversation["analyses"]),
                "user_messages": list(conversation["user_messages"]),
                "turns": conversation["turns"],
                "ticket": dict(conversation["ticket"]) if conversation["ticket"] else None,
            }

    def link_ticket(self, session_id, ticket_id, turns):
        """Remember which ticket was created at which point (prevents duplicates)."""
        with self._lock:
            conversation = self._conversations.get(session_id)
            if conversation is not None:
                conversation["ticket"] = {"ticket_id": ticket_id, "turns": turns}

    # --------------------------------------------------------------- internals

    @staticmethod
    def _check_session_id(session_id):
        if not isinstance(session_id, str) or not SESSION_ID_PATTERN.match(session_id):
            raise ServiceError("Invalid session. Please refresh the page.", 400, "invalid_session")

    def _get_or_create(self, session_id):
        conversation = self._conversations.get(session_id)
        if conversation is None:
            conversation = {
                "history": [],
                "user_messages": [],
                "analyses": [],
                "turns": 0,
                "ticket": None,
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
            self._conversations[session_id] = conversation
            while len(self._conversations) > MAX_CONVERSATIONS:
                self._conversations.popitem(last=False)
        else:
            self._conversations.move_to_end(session_id)
        return conversation
