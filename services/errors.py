"""Shared error type used by every service in TechAssist AI.

Raising a ServiceError anywhere in the backend makes Flask return a clean
JSON error to the browser (see the error handler in app.py), so the
frontend can always show a helpful message instead of crashing.
"""


class ServiceError(Exception):
    """An expected, user-presentable error.

    message     -- friendly text that is safe to show in the UI
    status_code -- HTTP status code to return (400, 404, 429, 503 ...)
    code        -- short machine-readable label, e.g. "invalid_request"
    """

    def __init__(self, message, status_code=400, code="error"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
