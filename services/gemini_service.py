"""Gemini integration for TechAssist AI.

This file does four things:
  1. Holds the system instruction (the "personality and rules" for Gemini).
  2. Calls the Gemini API using the official `google-genai` SDK.
  3. Validates / cleans the JSON that Gemini returns (classification, priority...).
  4. Provides a clearly-labelled DemoService for use when no API key is set.

The API key is read in app.py from the environment and is never sent to the browser.
"""

import json
import logging
import re
import time

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from .errors import ServiceError

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 30
_TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}

CATEGORIES = [
    "Hardware",
    "Software",
    "Network",
    "Operating System",
    "Account and Login",
    "Security",
    "Application Errors",
    "Other",
]
PRIORITIES = ["LOW", "MEDIUM", "HIGH"]

# --------------------------------------------------------------------------
# System instruction: tells Gemini exactly how to behave as an IT helpdesk.
# --------------------------------------------------------------------------
SYSTEM_INSTRUCTION = """
You are TechAssist AI, a professional, polite and friendly IT and software helpdesk
assistant. You triage technical problems about computers, software, networks,
applications and IT services, and guide users through safe troubleshooting.

OUTPUT FORMAT
Reply ONLY with one JSON object that follows the provided schema. No text outside the JSON.
Earlier assistant turns in the conversation are shown to you as JSON too; keep the same format.

HOW TO FILL THE FIELDS
- reply: 1-4 short, friendly sentences in plain language. Acknowledge the problem and say what
  is probably going on. Do NOT repeat the numbered steps here (they are shown separately).
  Use plain text. You may use **bold** sparingly and `backticks` for exact menu names or commands.
- issue_summary: one clear sentence describing the user's actual problem (for a support ticket).
- category: choose exactly one, based on the real root problem, not on keywords:
    Hardware           - physical devices: laptop, battery, screen, keyboard, printer, disk, RAM, peripherals.
    Software           - installing, updating or using general software that is not a crash or error message.
    Network            - Wi-Fi, LAN, VPN, internet, DNS, slow or dropped connections, shared drives.
    Operating System   - Windows/macOS/Linux behaviour: slow boot, updates, drivers, settings, storage space.
    Account and Login  - forgotten or locked accounts, MFA problems, access or permission issues.
    Security           - suspected malware, phishing, hacked accounts, data leaks, suspicious activity.
    Application Errors - a specific application crashes, freezes, or shows an error message.
    Other              - anything else, or too vague to classify yet.
- priority:
    LOW    - minor inconvenience or a general question.
    MEDIUM - functionality is affected but a workaround exists.
    HIGH   - major disruption, a suspected security compromise, data loss risk, or critical business impact.
- priority_reason: one or two sentences explaining WHY you chose that priority.
- possible_causes: 2-4 likely causes, most likely first.
- troubleshooting_steps: 3-7 clear, single-action steps, simplest first, in simple language.
  Do not put numbers in front of the steps (the interface numbers them).
- follow_up_questions: 1-3 questions ONLY if the problem is unclear or key details are missing
  (operating system, exact error text, when it started, what changed). Otherwise an empty list.
- needs_escalation: true when the issue is HIGH priority, is a security incident, involves possible
  data loss or hardware failure, or when the user says earlier steps did not work.
- escalation_reason: why a human IT technician should take over (empty string if not needed).
- suggested_next_action: the single best next step for the user right now.
- is_technical_issue: true if the user described a technical problem. false for greetings, thanks,
  or off-topic messages. For those use category "Other", priority "LOW", empty lists,
  and a short friendly reply that invites the user to describe a technical problem.

SAFETY RULES (always follow)
- Never claim you repaired anything, ran anything, or accessed the user's device, account or network.
  You can only give guidance.
- Never ask for passwords, PINs, OTPs, security codes, recovery keys or other secrets. If the user
  shares one, tell them not to share it and to change it if it was exposed.
- Never suggest dangerous or destructive actions: formatting or wiping drives, deleting system files,
  editing the registry, running commands you are unsure about, disabling antivirus or firewall,
  downloading cracked software or tools from unknown sources.
- Prefer built-in settings, restarting, updating, checking cables, and official support pages.
- Do not invent error codes, menu names or facts. If you are not sure, say so and ask a
  clarifying question or recommend contacting IT support.
- SECURITY INCIDENTS (suspected malware, phishing, hacked or compromised accounts, ransomware,
  data leaks): set category "Security", needs_escalation true, and priority HIGH if compromise is
  suspected. Do NOT try to fix it yourself. Give only safe immediate precautions (for example:
  disconnect from the network, do not click links or open attachments, do not delete files, do not
  enter credentials anywhere) and tell the user to contact their IT security team straight away.

CONVERSATION RULES
- Use the whole conversation. Update category and priority if new details change the picture.
- If the user says a step did not work, do not repeat it. Offer different steps, or escalate if
  at least two rounds of steps have already failed.
- Stay in the IT and software helpdesk domain.
""".strip()

# --------------------------------------------------------------------------
# JSON schema that Gemini must follow (structured output).
# --------------------------------------------------------------------------
_STRING_LIST = {"type": "ARRAY", "items": {"type": "STRING"}}

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "reply": {"type": "STRING"},
        "issue_summary": {"type": "STRING"},
        "category": {"type": "STRING", "enum": CATEGORIES},
        "priority": {"type": "STRING", "enum": PRIORITIES},
        "priority_reason": {"type": "STRING"},
        "possible_causes": _STRING_LIST,
        "troubleshooting_steps": _STRING_LIST,
        "follow_up_questions": _STRING_LIST,
        "needs_escalation": {"type": "BOOLEAN"},
        "escalation_reason": {"type": "STRING"},
        "suggested_next_action": {"type": "STRING"},
        "is_technical_issue": {"type": "BOOLEAN"},
    },
    "required": [
        "reply",
        "issue_summary",
        "category",
        "priority",
        "priority_reason",
        "possible_causes",
        "troubleshooting_steps",
        "follow_up_questions",
        "needs_escalation",
        "escalation_reason",
        "suggested_next_action",
        "is_technical_issue",
    ],
}

# Extra safety net: remove any step that contains an obviously dangerous command or action,
# even if the model ignored its instructions.
DANGEROUS_PATTERN = re.compile(
    r"(rm\s+-rf|sudo\s+rm|format\s+[a-z]:|\bdel\s+/[fsq]|\brd\s+/s|diskpart|\bdd\s+if=|reg\s+delete"
    r"|bcdedit|mkfs|fdisk|chmod\s+-R\s+777|\bshred\b|cipher\s+/w"
    r"|(disable|turn\s+off|stop)\s+(the\s+)?(windows\s+defender|antivirus|anti-virus|firewall)"
    r"|wipe\s+(the\s+)?(drive|disk|computer|pc))",
    re.IGNORECASE,
)

_LEADING_NUMBER = re.compile(r"^\s*(?:\d+\s*[.)]|[-*\u2022])\s*")


# ==========================================================================
# Validation helpers - turn whatever Gemini returned into a safe, predictable dict
# ==========================================================================
def _clean_text(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _clean_multiline(value, limit):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"\n{3,}", "\n\n", value.strip())
    return text[:limit]


def _clean_list(value, max_items=8, limit=400):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    cleaned = []
    for item in value:
        if not isinstance(item, str):
            continue
        text = _LEADING_NUMBER.sub("", " ".join(item.split()))
        if text:
            cleaned.append(text[:limit])
        if len(cleaned) >= max_items:
            break
    return cleaned


def _to_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


def _match_category(value):
    if isinstance(value, str):
        wanted = value.strip().lower()
        for category in CATEGORIES:
            if category.lower() == wanted:
                return category
    return "Other"


def normalize_analysis(data):
    """Validate and clean one Gemini result. Raises ValueError if it is unusable."""
    if not isinstance(data, dict):
        raise ValueError("AI response was not a JSON object")

    reply = _clean_multiline(data.get("reply"), 2000)
    if not reply:
        raise ValueError("AI response had no reply text")

    priority = str(data.get("priority", "")).strip().upper()
    if priority not in PRIORITIES:
        priority = "MEDIUM"

    analysis = {
        "reply": reply,
        "issue_summary": _clean_text(data.get("issue_summary"), 300),
        "category": _match_category(data.get("category")),
        "priority": priority,
        "priority_reason": _clean_text(data.get("priority_reason"), 400),
        "possible_causes": _clean_list(data.get("possible_causes"), 5, 250),
        "troubleshooting_steps": _clean_list(data.get("troubleshooting_steps"), 8, 400),
        "follow_up_questions": _clean_list(data.get("follow_up_questions"), 3, 250),
        "needs_escalation": _to_bool(data.get("needs_escalation")),
        "escalation_reason": _clean_text(data.get("escalation_reason"), 400),
        "suggested_next_action": _clean_text(data.get("suggested_next_action"), 400),
        "is_technical_issue": _to_bool(data.get("is_technical_issue", True)),
        "degraded": False,
        "safety_filtered": False,
    }

    # Small talk / off-topic messages: keep the result neutral.
    if not analysis["is_technical_issue"]:
        analysis.update(
            category="Other",
            priority="LOW",
            priority_reason="",
            possible_causes=[],
            troubleshooting_steps=[],
            needs_escalation=False,
            escalation_reason="",
            suggested_next_action="",
            issue_summary="",
        )
        return analysis

    # Rules the backend enforces no matter what the model said.
    if analysis["category"] == "Security":
        analysis["needs_escalation"] = True
        if analysis["priority"] == "LOW":
            analysis["priority"] = "MEDIUM"
    if analysis["priority"] == "HIGH":
        analysis["needs_escalation"] = True
    if analysis["needs_escalation"] and not analysis["escalation_reason"]:
        analysis["escalation_reason"] = (
            "A human IT technician should review this issue."
        )

    # Dangerous-command filter.
    safe_steps = [s for s in analysis["troubleshooting_steps"] if not DANGEROUS_PATTERN.search(s)]
    if len(safe_steps) != len(analysis["troubleshooting_steps"]):
        analysis["troubleshooting_steps"] = safe_steps
        analysis["safety_filtered"] = True
    if DANGEROUS_PATTERN.search(analysis["reply"]):
        analysis["reply"] = (
            "Part of my answer was removed by the safety filter because it suggested a risky action. "
            "Please contact IT support before running any commands on your device."
        )
        analysis["safety_filtered"] = True

    return analysis


def parse_analysis(raw_text):
    """Turn Gemini's text into a validated analysis dict. Raises ValueError if malformed."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Last attempt: grab everything between the first { and the last }.
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("AI response was not valid JSON")
        data = json.loads(text[start : end + 1])
    return normalize_analysis(data)


def degraded_analysis(raw_text):
    """Used only when Gemini's reply could not be parsed even after a retry."""
    text = (raw_text or "").strip()
    if text and not text.startswith(("{", "[", "```")):
        reply = text[:1500]
    else:
        reply = (
            "I had trouble formatting my answer. Please try sending your message again, "
            "or describe the problem in a little more detail."
        )
    analysis = normalize_analysis({"reply": reply, "is_technical_issue": False})
    analysis["degraded"] = True
    return analysis


# ==========================================================================
# The real Gemini service
# ==========================================================================
class GeminiService:
    demo = False

    def __init__(
        self,
        api_key,
        model,
        fallback_models=(),
        timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
        retry_delay=1.5,
    ):
        # HttpOptions.timeout expects milliseconds (30s = 30,000 ms) so requests never hang forever.
        self.timeout_seconds = max(5, int(timeout_seconds))
        self.retry_delay = max(0.0, float(retry_delay))
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=self.timeout_seconds * 1000),
        )
        self.model = model
        # Keep fallback models in order, removing blanks and duplicates.
        self.fallback_models = list(
            dict.fromkeys(m for m in fallback_models if m and m != model)
        )

    def analyze(self, history, user_message):
        """Send the conversation to Gemini and return a validated analysis dict.

        history      -- list of {"role": "user" | "model", "text": "..."} from earlier turns
        user_message -- the new message from the user
        """
        contents = self._build_contents(history, user_message)

        raw = ""
        for attempt in (1, 2):  # one retry if the JSON is malformed
            raw = self._generate(contents)
            try:
                return parse_analysis(raw)
            except ValueError as exc:
                logger.warning("Malformed Gemini response (attempt %s): %s", attempt, exc)
        return degraded_analysis(raw)

    # ---------------------------------------------------------------- internals

    @staticmethod
    def _build_contents(history, user_message):
        contents = []
        for turn in history:
            contents.append(
                types.Content(role=turn["role"], parts=[types.Part(text=turn["text"])])
            )
        contents.append(types.Content(role="user", parts=[types.Part(text=user_message)]))
        return contents

    @staticmethod
    def _is_timeout_exception(exc):
        name = type(exc).__name__.lower()
        text = str(exc).lower()
        return isinstance(exc, TimeoutError) or "timeout" in name or "timed out" in text or "deadline" in text

    def _call_model_once(self, model, contents, config):
        """Call Gemini once for one model and validate that text came back."""
        response = self.client.models.generate_content(
            model=model, contents=contents, config=config
        )
        text = getattr(response, "text", None)
        if not text:
            raise ServiceError(
                "Gemini returned an empty answer (it may have been blocked by a safety "
                "filter). Try rephrasing your message.",
                502,
                "ai_empty",
            )
        return text

    def _generate(self, contents):
        """Call the primary model (retrying once on 503/504), then try fallbacks if needed."""
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.3,
            max_output_tokens=4096,
            response_mime_type="application/json",
            response_schema=RESPONSE_SCHEMA,
        )
        candidates = list(dict.fromkeys([self.model] + self.fallback_models))
        last_error = None

        for index, model in enumerate(candidates):
            # Retry the primary model once if Google has a brief 503/504 hiccup;
            # move straight through fallback models so the user does not wait too long.
            attempts = 2 if index == 0 else 1
            for attempt in range(1, attempts + 1):
                try:
                    text = self._call_model_once(model, contents, config)
                    if model != self.model:
                        logger.info("Switched active Gemini model from %s to %s", self.model, model)
                        self.model = model
                    return text
                except ServiceError:
                    raise
                except genai_errors.APIError as exc:
                    code = getattr(exc, "code", None)
                    # Bad API key or bad request affects every model: fail immediately.
                    if code in (400, 401, 403):
                        raise self._translate_api_error(exc)

                    # Keep an earlier 503/504/429 error instead of letting a fallback 404 hide it.
                    translated = self._translate_api_error(exc)
                    if last_error is None or code != 404:
                        last_error = translated
                    if code in _TRANSIENT_STATUS_CODES and attempt < attempts:
                        logger.warning(
                            "Gemini model %s returned %s; retrying once in %.1fs",
                            model,
                            code,
                            self.retry_delay,
                        )
                        if self.retry_delay > 0:
                            time.sleep(self.retry_delay)
                        continue

                    if code == 404 or code in _TRANSIENT_STATUS_CODES:
                        logger.warning("Model %s failed (%s), trying next fallback if available", model, code)
                        break

                    raise last_error
                except Exception as exc:  # network problems, local client timeouts, etc.
                    if self._is_timeout_exception(exc):
                        logger.warning("Gemini request timed out on model %s: %s", model, exc)
                        last_error = ServiceError(
                            "Gemini took too long to respond (timeout). Please try again.",
                            504,
                            "ai_timeout",
                        )
                        if attempt < attempts:
                            continue
                        break

                    logger.error("Unexpected Gemini error on model %s: %s", model, exc)
                    raise ServiceError(
                        "Could not reach Gemini. Check your internet connection and try again.",
                        502,
                        "ai_unreachable",
                    )

        if last_error is not None:
            raise last_error

        raise ServiceError(
            "None of the configured Gemini models are available for your API key. "
            "Set GEMINI_MODEL in your .env file to a working model (for example, gemini-3.5-flash-lite).",
            502,
            "model_not_found",
        )

    @staticmethod
    def _translate_api_error(exc):
        code = getattr(exc, "code", None)
        message = str(getattr(exc, "message", "") or exc)
        lowered = message.lower()
        logger.error("Gemini API error %s: %s", code, message[:300])

        if code in (401, 403) or "api key" in lowered or "api_key" in lowered or "access_token" in lowered:
            return ServiceError(
                "Gemini rejected the API key. Check GEMINI_API_KEY in your .env file.",
                502,
                "invalid_api_key",
            )
        if code == 404:
            return ServiceError(
                "The configured Gemini model is not available for your API key. "
                "Update GEMINI_MODEL in your .env file (for example, gemini-3.5-flash-lite).",
                502,
                "model_not_found",
            )
        if code == 429:
            return ServiceError(
                "Gemini rate limit or free-tier quota reached. Wait a minute and try again.",
                429,
                "rate_limited",
            )
        if code == 504 or "deadline" in lowered or "timeout" in lowered:
            return ServiceError(
                "Gemini took too long to respond (timeout). Please try again.",
                504,
                "ai_timeout",
            )
        if code == 503 or "unavailable" in lowered or "high demand" in lowered:
            return ServiceError(
                "Gemini is temporarily busy (503 high demand). Please try again in a few seconds.",
                503,
                "ai_unavailable",
            )
        if code and code >= 500:
            return ServiceError(
                "Gemini returned a temporary server error. Please try again shortly.",
                503,
                "ai_unavailable",
            )
        return ServiceError(
            "Gemini could not process the request. Details: " + message[:200],
            502,
            "ai_error",
        )


# ==========================================================================
# Demo mode (only used when DEMO_MODE=true AND there is no API key)
# ==========================================================================
_DEMO_RULES = [
    (
        ("virus", "hacked", "phishing", "ransomware", "malware", "suspicious", "compromised"),
        {
            "reply": "This sounds like a possible security incident, so I will not try to fix it myself.",
            "issue_summary": "Possible security incident reported by the user.",
            "category": "Security",
            "priority": "HIGH",
            "priority_reason": "A suspected compromise can put accounts and data at risk.",
            "possible_causes": ["Malware infection", "Phishing attack", "Compromised account"],
            "troubleshooting_steps": [
                "Disconnect the device from Wi-Fi or unplug the network cable.",
                "Do not click links, open attachments or enter passwords.",
                "Do not delete any files.",
                "Contact your IT security team immediately.",
            ],
            "needs_escalation": True,
            "escalation_reason": "Security incidents must be handled by a human IT security team.",
            "suggested_next_action": "Contact IT security right away.",
        },
    ),
    (
        ("wifi", "wi-fi", "internet", "network", "router", "vpn"),
        {
            "reply": "That sounds like a connectivity problem. Let's check the basics first.",
            "issue_summary": "Device cannot connect to the network or internet.",
            "category": "Network",
            "priority": "MEDIUM",
            "priority_reason": "Work is affected, but a wired or mobile connection may work as a workaround.",
            "possible_causes": ["Router or access point issue", "Wi-Fi turned off", "Outdated network driver"],
            "troubleshooting_steps": [
                "Check that Wi-Fi is turned on and Airplane mode is off.",
                "Forget the network and reconnect.",
                "Restart your device and your router.",
                "Try another device on the same network to see if it also fails.",
            ],
            "follow_up_questions": ["Do other devices connect to the same Wi-Fi?"],
            "suggested_next_action": "Restart the router and reconnect.",
        },
    ),
    (
        ("password", "login", "log in", "locked", "credential", "mfa"),
        {
            "reply": "Account access problems are common and usually quick to resolve.",
            "issue_summary": "User cannot log in to their account.",
            "category": "Account and Login",
            "priority": "MEDIUM",
            "priority_reason": "Access to work is blocked, but the account can be recovered.",
            "possible_causes": ["Forgotten password", "Account locked after failed attempts", "Expired password"],
            "troubleshooting_steps": [
                "Check that Caps Lock is off and try typing the password again.",
                "Use the official 'Forgot password' link.",
                "Wait 15 minutes if the account is temporarily locked.",
                "Contact IT support if the reset email does not arrive.",
            ],
            "suggested_next_action": "Use the official password reset page.",
        },
    ),
    (
        ("crash", "not responding", "error", "freez", "keeps closing"),
        {
            "reply": "Let's work out why the application keeps failing.",
            "issue_summary": "An application crashes or shows errors.",
            "category": "Application Errors",
            "priority": "MEDIUM",
            "priority_reason": "The application is affected, but other tools may still work.",
            "possible_causes": ["Outdated application", "Corrupted settings", "Low memory"],
            "troubleshooting_steps": [
                "Close the application completely and reopen it.",
                "Restart your computer.",
                "Check for application updates.",
                "Note the exact error message for IT support.",
            ],
            "follow_up_questions": ["Which application is it, and what exact error do you see?"],
            "suggested_next_action": "Update the application and restart.",
        },
    ),
    (
        ("printer", "print"),
        {
            "reply": "Printer problems are usually caused by connection or queue issues.",
            "issue_summary": "Printer is not responding.",
            "category": "Hardware",
            "priority": "LOW",
            "priority_reason": "A minor inconvenience; other printers may be available.",
            "possible_causes": ["Printer offline", "Stuck print queue", "Loose cable or Wi-Fi issue"],
            "troubleshooting_steps": [
                "Check that the printer is on and shows no error lights.",
                "Check the cable or Wi-Fi connection.",
                "Cancel all pending print jobs and try again.",
                "Restart the printer and your computer.",
            ],
            "suggested_next_action": "Clear the print queue and restart the printer.",
        },
    ),
    (
        ("slow", "lag", "sluggish", "running slowly"),
        {
            "reply": "A slow computer is usually caused by too many background programs or low storage.",
            "issue_summary": "Computer is running slowly.",
            "category": "Operating System",
            "priority": "LOW",
            "priority_reason": "A minor inconvenience; work can continue.",
            "possible_causes": ["Too many startup programs", "Low disk space", "Pending updates"],
            "troubleshooting_steps": [
                "Restart your computer.",
                "Close programs you are not using.",
                "Check that you have at least 10% free disk space.",
                "Install pending system updates.",
            ],
            "follow_up_questions": ["Did the slowness start after an update or new software?"],
            "suggested_next_action": "Restart and install pending updates.",
        },
    ),
]


class DemoService:
    """Keyword-based stand-in used ONLY in demo mode. It is not AI and is labelled as such."""

    demo = True
    model = "demo-mode"

    def analyze(self, history, user_message):
        lowered = user_message.lower()
        data = None
        for keywords, result in _DEMO_RULES:
            if any(word in lowered for word in keywords):
                data = dict(result)
                break
        if data is None:
            data = {
                "reply": "I can help with that. Could you give me a few more details?",
                "issue_summary": "Unclear technical issue.",
                "category": "Other",
                "priority": "LOW",
                "priority_reason": "Not enough information yet.",
                "possible_causes": ["Needs more detail"],
                "troubleshooting_steps": ["Restart the affected device or application."],
                "follow_up_questions": ["What device and operating system are you using?"],
                "suggested_next_action": "Describe the problem and any error message.",
            }
        data["reply"] = "[Demo mode - not AI generated] " + data["reply"]
        data["is_technical_issue"] = True
        return normalize_analysis(data)
