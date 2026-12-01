# TechAssist AI

**AI-Powered IT & Software Helpdesk Triage System**

TechAssist AI is a chatbot that helps people describe a technical problem in plain language, then identifies the problem type, judges how urgent it is, walks through safe step-by-step troubleshooting, and creates a support ticket when a human needs to take over. It uses Google's Gemini API through the official `google-genai` SDK.

---

## 1. Project overview

Users type a problem such as "my laptop is running very slowly". The Flask backend sends the conversation to Gemini with a detailed helpdesk system instruction. Gemini replies with structured JSON (category, priority, reason, causes, steps, follow-up questions). The backend validates that JSON and the web interface shows it as chat messages plus a live **Triage** panel. One click on **Generate Support Ticket** saves a ticket to `data/tickets.json`.

## 2. Problem statement

IT helpdesks spend a large share of their time on repetitive first-line problems (Wi-Fi, slow computers, forgotten logins) and on sorting tickets by type and urgency. Users often describe problems vaguely, and tickets arrive without the details a technician needs.

## 3. Objectives

- Understand technical problems written in natural language.
- Classify each issue into one of eight categories and assign LOW / MEDIUM / HIGH priority with a reason.
- Provide clear, safe, numbered troubleshooting steps, and ask follow-up questions when details are missing.
- Send security incidents to human IT support instead of attempting automated fixes.
- Produce well-structured support tickets so technicians start with the right information.

## 4. Features

| Area | What it does |
|---|---|
| AI chatbot | Gemini-powered replies, conversation memory during the session, typing indicator, empty-message and API-error handling |
| Classification | Hardware, Software, Network, Operating System, Account and Login, Security, Application Errors, Other |
| Priority | LOW / MEDIUM / HIGH with an explanation; HIGH and Security issues are always escalated |
| Troubleshooting | Possible causes, numbered steps, follow-up questions, escalation advice |
| Tickets | Unique ID (e.g. `TKT-20261201-001`), category, priority, date/time, steps suggested, next action, status "Open", saved to JSON, ticket history viewer, copy-to-clipboard |
| Chat management | New chat, Clear conversation, welcome screen with example prompts |
| Safety | Backend filter removes dangerous commands, passwords/OTPs are redacted before reaching the AI, no API key in the browser, CSP and security headers |
| Reliability | Malformed AI JSON is retried once, then handled gracefully; model fallback list; clear error messages |

## 5. Technology stack

- **Frontend:** HTML5, CSS3, vanilla JavaScript
- **Backend:** Python 3.10+, Flask
- **AI:** Google Gemini API via `google-genai`
- **Storage:** JSON file (`data/tickets.json`), behind a `TicketStore` interface so SQLite can replace it later
- **Tools:** VS Code, Git, GitHub

## 6. Project folder structure

```
TechAssist-AI/
├── app.py                  Flask app and API routes
├── requirements.txt
├── .env.example            Template for your secrets (copy to .env)
├── .gitignore
├── README.md
│
├── templates/
│   └── index.html          The single page of the web app
│
├── static/
│   ├── style.css           Dark navy / blue / cyan design
│   └── script.js           Chat, triage panel, tickets (frontend logic)
│
├── data/
│   └── tickets.json        Saved support tickets
│
├── services/               Backend logic, split by responsibility
│   ├── gemini_service.py   System instruction, Gemini call, JSON validation, demo mode
│   ├── chat_service.py     Conversation memory, input checks, secret redaction
│   ├── ticket_service.py   Ticket generation rules
│   ├── storage.py          TicketStore interface + JSON implementation
│   └── errors.py           Shared error type
│
└── tests/
    └── test_app.py         Offline automated tests (fake AI, no API key needed)
```

## 7. Installation instructions (Windows, VS Code)

Install [Python 3.10 or newer](https://www.python.org/downloads/) (tick **Add Python to PATH**) and [VS Code](https://code.visualstudio.com/). Open the `TechAssist-AI` folder in VS Code, then open a terminal with **Terminal > New Terminal** (PowerShell).

```powershell
# 1. Create a virtual environment
python -m venv venv

# 2. Activate it (Windows PowerShell)
venv\Scripts\Activate.ps1
#    If PowerShell blocks scripts, run this once and retry:
#    Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
#    Command Prompt (cmd) users: venv\Scripts\activate.bat

# 3. Install dependencies
pip install -r requirements.txt

# 4. Create your .env file from the template
copy .env.example .env
```

macOS / Linux: `python3 -m venv venv`, `source venv/bin/activate`, `cp .env.example .env`.

## 8. Gemini API configuration

1. Go to **https://aistudio.google.com/apikey** and sign in with a Google account.
2. Click **Create API key** (choose or create a project) and copy the key.
3. In VS Code open the `.env` file and paste it:

```
GEMINI_API_KEY=AIza...your_real_key...
GEMINI_MODEL=gemini-2.5-flash
```

4. Save the file. **Never** commit `.env` or share your key; `.gitignore` already excludes it.

The model name is configurable. If you see "model not found", set `GEMINI_MODEL` to another model shown in Google AI Studio for your key. The app also tries the models listed in `GEMINI_FALLBACK_MODELS`.

No key yet? Set `DEMO_MODE=true` in `.env` to try the interface with a few built-in rules. Replies are labelled "Demo mode" and are **not** AI.

## 9. How to run the project

```powershell
python app.py
```

Then open **http://127.0.0.1:5000** in your browser. Stop the server with `Ctrl+C`.

To run the automated tests (no API key or internet needed):

```powershell
python -m unittest discover -v
```

## 10. Sample chatbot interactions

**Example 1: slow laptop**

> **User:** My laptop is running very slowly.
> **TechAssist:** A slow laptop is often caused by too many background programs or low storage. Things to try: 1. Restart your laptop. 2. Close programs you are not using. 3. Check you have at least 10% free disk space. 4. Install pending system updates. *To help me narrow it down:* Did it start after an update?
> Triage panel: **Operating System**, **Low** priority (minor inconvenience, work can continue).

**Example 2: security incident**

> **User:** I clicked a link in an email and now my files are renamed and there is a ransom note.
> **TechAssist:** This looks like a serious security incident, so please do not try to fix it yourself. Immediately: disconnect from the network, do not delete files or pay anything, and contact your IT security team.
> Triage panel: **Security**, **High** priority, "Human support recommended".

**Example 3: ticket**

> The user clicks **Generate Support Ticket** and sees `TKT-20261201-001` with status **Open**, the category, priority, steps suggested and the suggested next action. The ticket is saved in `data/tickets.json` and appears under **Ticket history**.

> The "Troubleshooting steps" in a ticket are the steps TechAssist suggested during the chat. The app cannot know which ones the user actually tried, so the ticket lists what was provided.

## 11. Future scope

The code is split so these can be added without rewriting everything:

- **RAG knowledge retrieval and PDF upload:** add a retrieval step in `services/` before `GeminiService.analyze`.
- **SQLite / PostgreSQL:** implement a new `TicketStore` class in `storage.py` and pass it in `app.py`.
- **User authentication and admin dashboard:** add login routes and role checks around the existing API.
- **Ticket status tracking and assignment:** `TicketStore.update_ticket` already exists; add routes and statuses.
- **Analytics:** count categories and priorities from stored tickets.
- **ITSM integrations (Jira Service Management, ServiceNow):** add a service that forwards created tickets.
- **Multi-agent workflows:** split classification, troubleshooting and escalation into separate Gemini calls.

---

## Test cases

Run these in the browser with a real API key.

| # | Input | Expected result |
|---|---|---|
| 1 | "My laptop is running very slowly." | Category Operating System or Hardware, LOW/MEDIUM priority, numbered steps, a follow-up question; triage panel fills in |
| 2 | "I cannot connect to Wi-Fi." | Category Network, MEDIUM priority, steps such as restarting the router; Generate Support Ticket becomes enabled |
| 3 | "I got an email asking for my bank login and I typed my details." | Category Security, HIGH priority, escalation message, no self-service fixes, no password requests |
| 4 | Press Send with an empty box | A toast says "Type a message first"; nothing is sent |
| 5 | Describe a problem, reply "that did not work", reply again "still not working" | The assistant gives different steps (no repeats) and recommends escalation |
| 6 | Type "my password is Hunter2!" with a Wi-Fi problem | The password is shown as `[REDACTED]` in the notice; the AI never receives it |
| 7 | After a problem, click Generate Support Ticket twice | One ticket only; the second click shows the existing ticket; `data/tickets.json` has one new entry |
| 8 | Stop the internet or use a wrong key | A clear error bubble with a "Try again" button appears |
| 9 | Click New chat after a conversation | Messages clear, triage panel resets, the AI forgets earlier context |
| 10 | Say "hello, thanks" | A friendly reply; the triage panel does not change and no ticket is offered |

## Upload to GitHub

1. Create a free account at github.com and click **New repository**. Name it `TechAssist-AI`. Leave it empty (no README, no .gitignore).
2. In the VS Code terminal, inside the project folder:

```powershell
git init
git add .
git status          # confirm that .env is NOT listed
git commit -m "Initial commit: TechAssist AI helpdesk triage chatbot"
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/TechAssist-AI.git
git push -u origin main
```

3. If Git asks you to sign in, use your GitHub account (a browser window opens) or a personal access token as the password.
4. If you ever commit your API key by mistake, delete the key in Google AI Studio and create a new one.

## Troubleshooting

- **"Gemini API key not found" banner:** `.env` is missing, misnamed (it must be `.env`, not `.env.txt`) or the server was not restarted after editing it.
- **"Gemini rejected the API key":** the key was copied incorrectly or was revoked.
- **"Rate limit or quota reached":** free-tier limits; wait a minute.
- **"Model not found":** change `GEMINI_MODEL` in `.env`.
- **Port 5000 busy:** close the other program or change the port at the bottom of `app.py`.
