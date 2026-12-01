"""Automated tests for TechAssist AI.

They use a FAKE AI service, so they run offline and never use your API key.
Run them from the project folder with:

    python -m unittest discover -v
"""

import json
import os
import tempfile
import unittest

from types import SimpleNamespace

from google.genai import errors as genai_errors

from app import create_app
from services.chat_service import redact_secrets
from services.errors import ServiceError
from services.gemini_service import (
    GeminiService,
    degraded_analysis,
    normalize_analysis,
    parse_analysis,
)
from services.storage import JsonTicketStore

SESSION = "test-session-0001"


def good_payload(**overrides):
    data = {
        "reply": "That sounds like a Wi-Fi problem.",
        "issue_summary": "Laptop cannot connect to Wi-Fi.",
        "category": "Network",
        "priority": "MEDIUM",
        "priority_reason": "Work is affected but a cable is a workaround.",
        "possible_causes": ["Router issue", "Wi-Fi switched off"],
        "troubleshooting_steps": ["1. Turn Wi-Fi off and on.", "Restart the router."],
        "follow_up_questions": [],
        "needs_escalation": False,
        "escalation_reason": "",
        "suggested_next_action": "Restart the router.",
        "is_technical_issue": True,
    }
    data.update(overrides)
    return data


class FakeAI:
    """Pretends to be Gemini: returns whatever payload we give it."""

    demo = False
    model = "fake-model"

    def __init__(self, payload=None):
        self.payload = payload or good_payload()
        self.calls = []

    def analyze(self, history, message):
        self.calls.append((list(history), message))
        return normalize_analysis(self.payload)


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tickets_file = os.path.join(self.tmp.name, "tickets.json")
        self.ai = FakeAI()
        self.client = create_app(self.ai, self.tickets_file).test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def chat(self, message="My Wi-Fi is not working", session=SESSION):
        return self.client.post("/api/chat", json={"session_id": session, "message": message})

    # ---- basic pages and validation
    def test_homepage_loads(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"TechAssist AI", response.data)
        self.assertIn(b"Generate Support Ticket", response.data)

    def test_health_never_contains_api_key(self):
        data = self.client.get("/api/health").get_json()
        self.assertTrue(data["ai_configured"])
        self.assertNotIn("key", json.dumps(data).lower().replace("api_key", ""))

    def test_empty_message_rejected(self):
        response = self.chat("   ")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "empty_message")

    def test_invalid_json_and_session_rejected(self):
        self.assertEqual(self.client.post("/api/chat", data="not json").status_code, 400)
        self.assertEqual(self.chat("hi", session="bad id!").status_code, 400)

    def test_message_too_long_rejected(self):
        self.assertEqual(self.chat("a" * 2001).status_code, 400)

    # ---- chat + context
    def test_chat_returns_analysis(self):
        data = self.chat().get_json()
        self.assertEqual(data["analysis"]["category"], "Network")
        self.assertEqual(data["analysis"]["priority"], "MEDIUM")
        # numbering added by the model is stripped
        self.assertEqual(data["analysis"]["troubleshooting_steps"][0], "Turn Wi-Fi off and on.")

    def test_conversation_context_is_sent(self):
        self.chat("My Wi-Fi is not working")
        self.chat("I already restarted the router")
        history, message = self.ai.calls[1]
        self.assertEqual(message, "I already restarted the router")
        self.assertEqual([t["role"] for t in history], ["user", "model"])

    def test_reset_clears_context(self):
        self.chat("first")
        self.client.post("/api/chat/reset", json={"session_id": SESSION})
        self.chat("second")
        self.assertEqual(self.ai.calls[1][0], [])

    def test_ai_not_configured_gives_helpful_error(self):
        client = create_app(None, self.tickets_file).test_client()
        response = client.post("/api/chat", json={"session_id": SESSION, "message": "hello there"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("GEMINI_API_KEY", response.get_json()["error"]["message"])

    def test_secrets_are_redacted_before_reaching_ai(self):
        data = self.chat("my password is Hunter2! and wifi fails").get_json()
        self.assertEqual(self.ai.calls[0][1], "my password is [REDACTED] and wifi fails")
        self.assertTrue(data["warnings"])

    # ---- tickets
    def test_ticket_requires_an_issue(self):
        response = self.client.post("/api/tickets", json={"session_id": SESSION})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "no_issue")

    def test_ticket_is_created_saved_and_listed(self):
        self.chat()
        response = self.client.post("/api/tickets", json={"session_id": SESSION})
        self.assertEqual(response.status_code, 201)
        ticket = response.get_json()["ticket"]
        self.assertRegex(ticket["ticket_id"], r"^TKT-\d{8}-001$")
        self.assertEqual(ticket["status"], "Open")
        self.assertEqual(ticket["category"], "Network")
        self.assertIn("Restart the router.", ticket["troubleshooting_steps_attempted"])

        with open(self.tickets_file, encoding="utf-8") as handle:
            self.assertEqual(len(json.load(handle)), 1)

        listing = self.client.get("/api/tickets").get_json()["tickets"]
        self.assertEqual(listing[0]["ticket_id"], ticket["ticket_id"])
        single = self.client.get("/api/tickets/" + ticket["ticket_id"])
        self.assertEqual(single.status_code, 200)

    def test_double_click_does_not_duplicate_ticket(self):
        self.chat()
        first = self.client.post("/api/tickets", json={"session_id": SESSION})
        second = self.client.post("/api/tickets", json={"session_id": SESSION})
        self.assertEqual(second.status_code, 200)
        self.assertFalse(second.get_json()["created"])
        self.assertEqual(first.get_json()["ticket"]["ticket_id"], second.get_json()["ticket"]["ticket_id"])

    def test_bad_ticket_ids(self):
        self.assertEqual(self.client.get("/api/tickets/..%2Fsecret").status_code, 404)
        self.assertEqual(self.client.get("/api/tickets/TKT-20000101-999").status_code, 404)
        self.assertEqual(self.client.get("/api/tickets/nonsense").status_code, 400)

    def test_ticket_status_update_persists_and_validates(self):
        self.chat()
        ticket = self.client.post("/api/tickets", json={"session_id": SESSION}).get_json()["ticket"]
        ticket_id = ticket["ticket_id"]

        res = self.client.patch("/api/tickets/" + ticket_id, json={"status": "in progress"})
        self.assertEqual(res.status_code, 200)
        updated = res.get_json()["ticket"]
        self.assertEqual(updated["status"], "In Progress")
        self.assertTrue(updated.get("updated_at"))

        fetched = self.client.get("/api/tickets/" + ticket_id).get_json()["ticket"]
        self.assertEqual(fetched["status"], "In Progress")

        bad_status = self.client.patch("/api/tickets/" + ticket_id, json={"status": "Paused"})
        self.assertEqual(bad_status.status_code, 400)
        self.assertEqual(bad_status.get_json()["error"]["code"], "invalid_status")

        missing = self.client.patch("/api/tickets/TKT-20000101-999", json={"status": "Resolved"})
        self.assertEqual(missing.status_code, 404)

        bad_id = self.client.patch("/api/tickets/nonsense", json={"status": "Resolved"})
        self.assertEqual(bad_id.status_code, 400)

    def test_corrupt_tickets_file_is_recovered(self):
        with open(self.tickets_file, "w", encoding="utf-8") as handle:
            handle.write("{ broken json")
        store = JsonTicketStore(self.tickets_file)
        self.assertEqual(store.list_tickets(), [])
        self.assertTrue(any(".corrupt-" in name for name in os.listdir(self.tmp.name)))


class ValidationTests(unittest.TestCase):
    def test_security_issue_is_always_escalated(self):
        result = normalize_analysis(
            good_payload(category="security", priority="low", needs_escalation=False)
        )
        self.assertEqual(result["category"], "Security")
        self.assertTrue(result["needs_escalation"])
        self.assertNotEqual(result["priority"], "LOW")

    def test_high_priority_is_escalated(self):
        self.assertTrue(normalize_analysis(good_payload(priority="HIGH"))["needs_escalation"])

    def test_unknown_values_fall_back_safely(self):
        result = normalize_analysis(good_payload(category="Banana", priority="URGENT!!"))
        self.assertEqual(result["category"], "Other")
        self.assertEqual(result["priority"], "MEDIUM")

    def test_dangerous_steps_are_removed(self):
        result = normalize_analysis(
            good_payload(troubleshooting_steps=["Run rm -rf / to clean up", "Restart the PC", "Disable the firewall"])
        )
        self.assertEqual(result["troubleshooting_steps"], ["Restart the PC"])
        self.assertTrue(result["safety_filtered"])

    def test_malformed_json_handling(self):
        self.assertEqual(parse_analysis("```json\n" + json.dumps(good_payload()) + "\n```")["category"], "Network")
        self.assertEqual(parse_analysis("Sure! " + json.dumps(good_payload()) + " Done.")["category"], "Network")
        for bad in ("", "not json at all", "[1, 2]", "{}", '{"reply": ""}'):
            with self.assertRaises(ValueError):
                parse_analysis(bad)

    def test_degraded_analysis_is_not_a_ticketable_issue(self):
        result = degraded_analysis("{ half a json")
        self.assertTrue(result["degraded"])
        self.assertFalse(result["is_technical_issue"])

    def test_redaction_keeps_normal_sentences(self):
        self.assertEqual(redact_secrets("my password is wrong")[0], "my password is wrong")
        self.assertEqual(redact_secrets("OTP: 482913")[0], "OTP: [REDACTED]")


class GeminiServiceReliabilityTests(unittest.TestCase):
    """Offline tests for timeout, retry, fallback, and error messages in GeminiService."""

    def _service_with_script(self, outcomes, model="primary-model", fallbacks=("backup-model",)):
        service = GeminiService(
            api_key="test-only-placeholder",
            model=model,
            fallback_models=fallbacks,
            timeout_seconds=30,
            retry_delay=0,
        )
        seen_models = []
        queue = list(outcomes)

        def fake_generate_content(model, contents, config):
            seen_models.append(model)
            next_item = queue.pop(0)
            if isinstance(next_item, Exception):
                raise next_item
            return SimpleNamespace(text=next_item)

        service.client = SimpleNamespace(
            models=SimpleNamespace(generate_content=fake_generate_content)
        )
        return service, seen_models

    def test_retries_once_on_503_and_succeeds(self):
        err_503 = genai_errors.APIError(503, {"error": {"message": "high demand"}})
        svc, seen = self._service_with_script([err_503, json.dumps(good_payload())])
        result = svc.analyze([], "wifi broken")
        self.assertEqual(result["category"], "Network")
        self.assertEqual(seen, ["primary-model", "primary-model"])

    def test_falls_back_to_next_model_after_repeated_503(self):
        err_503 = genai_errors.APIError(503, {"error": {"message": "high demand"}})
        svc, seen = self._service_with_script([err_503, err_503, json.dumps(good_payload())])
        result = svc.analyze([], "wifi broken")
        self.assertEqual(result["category"], "Network")
        self.assertEqual(seen, ["primary-model", "primary-model", "backup-model"])
        self.assertEqual(svc.model, "backup-model")

    def test_401_fails_immediately_without_trying_fallbacks(self):
        err_401 = genai_errors.APIError(401, {"error": {"message": "API key not valid"}})
        svc, seen = self._service_with_script([err_401, json.dumps(good_payload())])
        with self.assertRaises(ServiceError) as ctx:
            svc.analyze([], "hi")
        self.assertEqual(ctx.exception.code, "invalid_api_key")
        self.assertEqual(seen, ["primary-model"])

    def test_timeout_reports_clear_timeout_error(self):
        svc, seen = self._service_with_script(
            [TimeoutError("Read timed out"), TimeoutError("Read timed out"), TimeoutError("Read timed out")]
        )
        with self.assertRaises(ServiceError) as ctx:
            svc.analyze([], "hi")
        self.assertEqual(ctx.exception.status_code, 504)
        self.assertEqual(ctx.exception.code, "ai_timeout")
        self.assertEqual(seen, ["primary-model", "primary-model", "backup-model"])

    def test_503_is_not_masked_by_fallback_404(self):
        err_503 = genai_errors.APIError(503, {"error": {"message": "high demand"}})
        err_404 = genai_errors.APIError(404, {"error": {"message": "not found"}})
        svc, seen = self._service_with_script([err_503, err_503, err_404])
        with self.assertRaises(ServiceError) as ctx:
            svc.analyze([], "hi")
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.code, "ai_unavailable")
        self.assertEqual(seen, ["primary-model", "primary-model", "backup-model"])


if __name__ == "__main__":
    unittest.main()
