"""TechAssist AI - Flask application entry point.

Run it with:   python app.py
Then open:     http://127.0.0.1:5000

Routes
  GET  /                    the web page
  GET  /api/health          is the AI configured? which model?
  POST /api/chat            send a user message, get the AI's analysis
  POST /api/chat/reset      clear the conversation memory for a session
  POST /api/tickets         generate a support ticket from the conversation
  GET  /api/tickets         list saved tickets (newest first)
  GET  /api/tickets/<id>    get one ticket
"""

import logging
import os

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from services.chat_service import ChatService
from services.errors import ServiceError
from services.gemini_service import DemoService, GeminiService
from services.storage import JsonTicketStore
from services.ticket_service import TicketService

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))  # reads GEMINI_API_KEY etc. from the .env file

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("techassist")

DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_FALLBACK_MODELS = "gemini-flash-latest,gemini-2.0-flash"


def _env_flag(name):
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def build_ai_service():
    """Create the Gemini service from environment variables.

    Returns None if no API key is set (and demo mode is off), so the app still
    starts and shows a helpful message instead of crashing.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_api_key_here":
        if _env_flag("DEMO_MODE"):
            logger.warning("No API key found - running in DEMO MODE (responses are not AI generated).")
            return DemoService()
        logger.warning("GEMINI_API_KEY is not set. Chat will show a setup message.")
        return None

    model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    fallbacks = [m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", DEFAULT_FALLBACK_MODELS).split(",")]
    return GeminiService(api_key=api_key, model=model, fallback_models=fallbacks)


def create_app(ai_service="auto", tickets_file=None):
    """Application factory. The arguments let the tests plug in a fake AI and a temp file."""
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 32 * 1024  # reject request bodies larger than 32 KB

    if ai_service == "auto":
        ai_service = build_ai_service()
    store = JsonTicketStore(tickets_file or os.path.join(BASE_DIR, "data", "tickets.json"))
    chat_service = ChatService(ai_service)
    ticket_service = TicketService(store, chat_service)

    # ----------------------------------------------------------------- helpers

    def json_body():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ServiceError("The request body must be a JSON object.", 400, "invalid_request")
        return data

    def error_response(message, status, code):
        return jsonify({"error": {"code": code, "message": message}}), status

    # ------------------------------------------------------------------ routes

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/health")
    def health():
        return jsonify(
            {
                "status": "ok",
                "ai_configured": ai_service is not None,
                "demo_mode": bool(getattr(ai_service, "demo", False)),
                "model": getattr(ai_service, "model", None),
            }
        )

    @app.post("/api/chat")
    def chat():
        data = json_body()
        result = chat_service.send_message(data.get("session_id"), data.get("message"))
        return jsonify(result)

    @app.post("/api/chat/reset")
    def chat_reset():
        data = json_body()
        chat_service.reset(data.get("session_id"))
        return jsonify({"status": "cleared"})

    @app.post("/api/tickets")
    def create_ticket():
        data = json_body()
        ticket, created = ticket_service.create_ticket(data.get("session_id"))
        return jsonify({"ticket": ticket, "created": created}), (201 if created else 200)

    @app.get("/api/tickets")
    def list_tickets():
        return jsonify({"tickets": ticket_service.list_tickets()})

    @app.get("/api/tickets/<ticket_id>")
    def get_ticket(ticket_id):
        return jsonify({"ticket": ticket_service.get_ticket(ticket_id)})

    # ---------------------------------------------------------- error handling

    @app.errorhandler(ServiceError)
    def handle_service_error(exc):
        return error_response(exc.message, exc.status_code, exc.code)

    @app.errorhandler(HTTPException)
    def handle_http_error(exc):
        if request.path.startswith("/api/"):
            return error_response(exc.description or exc.name, exc.code, exc.name.lower().replace(" ", "_"))
        return exc

    @app.errorhandler(Exception)
    def handle_unexpected_error(exc):
        logger.exception("Unexpected error")
        return error_response("Something went wrong on the server. Please try again.", 500, "server_error")

    @app.after_request
    def add_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
            "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'"
        )
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    return app


app = create_app()

if __name__ == "__main__":
    # debug=False is safer; set FLASK_DEBUG=1 in .env while you are editing code.
    app.run(host="127.0.0.1", port=5000, debug=_env_flag("FLASK_DEBUG"))
