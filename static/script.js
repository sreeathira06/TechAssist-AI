/* TechAssist AI - frontend logic (vanilla JavaScript).

   The browser never talks to Gemini directly. It only calls the Flask API:
     POST  /api/chat          send a message
     POST  /api/chat/reset    clear the conversation memory
     POST  /api/tickets       generate a support ticket
     GET   /api/tickets       list saved tickets
     PATCH /api/tickets/<id>  update a ticket's status
     GET   /api/health        check the server / AI configuration

   All text from the server is inserted with textContent (never innerHTML),
   so nothing a user or the AI writes can inject HTML into the page. */

(() => {
  "use strict";

  const ENDPOINTS = {
    chat: "/api/chat",
    reset: "/api/chat/reset",
    tickets: "/api/tickets",
    health: "/api/health",
  };

  // ------------------------------------------------------------ small helpers
  const $ = (id) => document.getElementById(id);

  /** Create an element: h("div", {class: "x", text: "hi"}, child, "text") */
  function h(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key === "data") Object.assign(node.dataset, value);
      else node.setAttribute(key, value);
    }
    for (const child of children) {
      if (child === null || child === undefined) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  /** Create an icon that points at a symbol defined in index.html. */
  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", "#i-" + name);
    svg.append(use);
    return svg;
  }

  /** Write text into a parent, turning **bold** and `code` into elements (safely). */
  function renderInline(parent, text) {
    const parts = String(text).split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
    for (const part of parts) {
      if (!part) continue;
      if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
        parent.append(h("strong", { text: part.slice(2, -2) }));
      } else if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
        parent.append(h("code", { text: part.slice(1, -1) }));
      } else {
        parent.append(document.createTextNode(part));
      }
    }
    return parent;
  }

  const titleCase = (s) => (s ? s.charAt(0) + s.slice(1).toLowerCase() : "");

  function formatDate(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso || "";
    return date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }

  function newSessionId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    return "s" + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  /** Call the Flask API and return parsed JSON, or throw an Error with a friendly message. */
  async function api(path, { method = "GET", body, timeoutMs = 70000 } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    let response;
    try {
      response = await fetch(path, {
        method,
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
        signal: controller.signal,
      });
    } catch (error) {
      if (error && error.name === "AbortError") {
        throw new Error("The request timed out while waiting for Gemini. Please try again.");
      }
      throw new Error("Cannot reach the TechAssist server. Check that it is still running.");
    } finally {
      clearTimeout(timer);
    }
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      /* response was not JSON */
    }
    if (!response.ok) {
      const message = data && data.error && data.error.message;
      throw new Error(message || "The request failed (error " + response.status + ").");
    }
    return data;
  }

  // -------------------------------------------------------------------- state
  const state = {
    sessionId: newSessionId(),
    busy: false,
    hasIssue: false,
    currentTicket: null,
  };

  const el = {
    app: $("app"),
    scrim: $("scrim"),
    messages: $("messages"),
    thread: $("thread"),
    welcome: $("welcome"),
    form: $("composer"),
    input: $("messageInput"),
    send: $("btnSend"),
    status: $("chatStatus"),
    banner: $("banner"),
    modelLabel: $("modelLabel"),
    ticketCount: $("ticketCount"),
    detailsEmpty: $("detailsEmpty"),
    detailsBody: $("detailsBody"),
    category: $("panelCategory"),
    summary: $("panelSummary"),
    priorityCard: $("priorityCard"),
    gauge: $("gauge"),
    priority: $("panelPriority"),
    priorityReason: $("panelPriorityReason"),
    escalationCard: $("escalationCard"),
    escalation: $("panelEscalation"),
    causes: $("panelCauses"),
    next: $("panelNext"),
    btnTicket: $("btnTicket"),
    ticketHint: $("ticketHint"),
    ticketDialog: $("ticketDialog"),
    ticketBody: $("ticketDialogBody"),
    historyDialog: $("historyDialog"),
    historyBody: $("historyBody"),
    toast: $("toast"),
  };

  // ------------------------------------------------------------ UI utilities
  let toastTimer = null;
  function showToast(message) {
    el.toast.textContent = message;
    el.toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (el.toast.hidden = true), 3200);
  }

  function scrollToBottom() {
    el.messages.scrollTop = el.messages.scrollHeight;
  }

  function setBusy(busy) {
    state.busy = busy;
    el.send.disabled = busy;
    el.input.disabled = busy;
    el.status.textContent = busy ? "TechAssist is thinking..." : "Ready to help";
    if (!busy) el.input.focus();
  }

  function closeDrawers() {
    el.app.classList.remove("nav-open", "details-open");
    el.scrim.hidden = true;
  }

  function openDrawer(name) {
    el.app.classList.add(name);
    el.scrim.hidden = false;
  }

  function autoGrow() {
    el.input.style.height = "auto";
    el.input.style.height = Math.min(el.input.scrollHeight, 160) + "px";
  }

  // ------------------------------------------------------------ chat bubbles
  function hideWelcome() {
    if (el.welcome) el.welcome.hidden = true;
  }

  function addUserMessage(text) {
    hideWelcome();
    el.thread.append(h("div", { class: "msg msg-user" }, h("div", { class: "bubble", text })));
    scrollToBottom();
  }

  function aiAvatar() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "avatar");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", "#i-logo");
    svg.append(use);
    return svg;
  }

  function addAssistantMessage(result) {
    const analysis = result.analysis;
    const bubble = h("div", { class: "bubble" });

    bubble.append(renderInline(h("p"), analysis.reply));

    if (analysis.troubleshooting_steps.length) {
      const list = h("ol", { class: "steps" });
      analysis.troubleshooting_steps.forEach((step) => list.append(renderInline(h("li"), step)));
      bubble.append(h("div", {}, h("p", { class: "block-title", text: "Things to try" }), list));
    }

    if (analysis.follow_up_questions.length) {
      const list = h("ul", { class: "bullets" });
      analysis.follow_up_questions.forEach((q) => list.append(h("li", { text: q })));
      bubble.append(h("div", {}, h("p", { class: "block-title", text: "To help me narrow it down" }), list));
    }

    if (analysis.needs_escalation) {
      const reason = analysis.escalation_reason || "A human IT technician should review this issue.";
      bubble.append(
        h(
          "div",
          { class: "callout" + (analysis.priority === "HIGH" ? " is-high" : "") },
          icon("alert"),
          h("div", {}, h("strong", { text: "Contact IT support. " }), reason)
        )
      );
    }

    if (analysis.safety_filtered) {
      bubble.append(h("p", { class: "note", text: "Some suggestions were removed by the safety filter." }));
    }
    if (analysis.degraded) {
      bubble.append(h("p", { class: "note", text: "This reply could not be classified. Try rephrasing your message." }));
    }
    for (const warning of result.warnings || []) {
      bubble.append(h("p", { class: "note", text: warning }));
    }

    const body = h("div", { class: "msg-body" }, bubble);

    if (analysis.demo || (analysis.reply || "").startsWith("[Demo mode")) {
      body.append(h("p", { class: "note demo", text: "Demo mode: this answer was not generated by Gemini." }));
    }
    if (analysis.is_technical_issue) {
      body.append(
        h(
          "div",
          { class: "tags" },
          h("span", { class: "tag", text: analysis.category }),
          h("span", { class: "tag", data: { level: analysis.priority }, text: titleCase(analysis.priority) + " priority" })
        )
      );
    }

    el.thread.append(h("div", { class: "msg msg-ai" }, aiAvatar(), body));
    scrollToBottom();
  }

  function addErrorMessage(message, retryText) {
    const bubble = h("div", { class: "bubble" }, h("p", { text: message }));
    const body = h("div", { class: "msg-body" }, bubble);
    const row = h("div", { class: "msg msg-ai is-error" }, aiAvatar(), body);
    if (retryText) {
      const retry = h("button", { class: "btn btn-ghost btn-small", type: "button", text: "Try again" });
      retry.addEventListener("click", () => {
        row.remove();
        sendMessage(retryText, { showUser: false });
      });
      body.append(h("div", { class: "msg-actions" }, retry));
    }
    el.thread.append(row);
    scrollToBottom();
  }

  let typingRow = null;
  function showTyping() {
    typingRow = h(
      "div",
      { class: "msg msg-ai", "aria-label": "TechAssist is typing" },
      aiAvatar(),
      h("div", { class: "bubble" }, h("div", { class: "typing" }, h("span"), h("span"), h("span")))
    );
    el.thread.append(typingRow);
    scrollToBottom();
  }
  function hideTyping() {
    if (typingRow) typingRow.remove();
    typingRow = null;
  }

  // ------------------------------------------------------------- triage panel
  function updatePanel(analysis) {
    state.hasIssue = true;
    el.detailsEmpty.hidden = true;
    el.detailsBody.hidden = false;

    el.category.textContent = analysis.category;
    el.summary.textContent = analysis.issue_summary;

    el.priorityCard.dataset.level = analysis.priority;
    el.gauge.dataset.level = analysis.priority;
    el.gauge.setAttribute("aria-label", "Priority: " + titleCase(analysis.priority));
    el.priority.textContent = titleCase(analysis.priority);
    el.priorityReason.textContent = analysis.priority_reason;

    el.escalationCard.hidden = !analysis.needs_escalation;
    el.escalation.textContent = analysis.escalation_reason || "A human IT technician should review this issue.";

    el.causes.replaceChildren(...analysis.possible_causes.map((c) => h("li", { text: c })));
    if (!analysis.possible_causes.length) el.causes.append(h("li", { class: "muted", text: "Not enough detail yet." }));

    el.next.textContent = analysis.suggested_next_action || "Answer the follow-up questions in the chat.";

    el.btnTicket.disabled = false;
    el.ticketHint.textContent = "Creates a ticket from this conversation and saves it.";
  }

  function resetPanel() {
    state.hasIssue = false;
    el.detailsEmpty.hidden = false;
    el.detailsBody.hidden = true;
    el.btnTicket.disabled = true;
    el.ticketHint.textContent = "Available after you describe a technical problem.";
  }

  // ------------------------------------------------------------- send message
  async function sendMessage(text, { showUser = true } = {}) {
    const message = text.trim();
    if (!message) {
      showToast("Type a message first.");
      return;
    }
    if (state.busy) return;

    if (showUser) addUserMessage(message);
    setBusy(true);
    showTyping();
    try {
      const result = await api(ENDPOINTS.chat, {
        method: "POST",
        body: { session_id: state.sessionId, message },
      });
      hideTyping();
      addAssistantMessage(result);
      if (result.analysis.is_technical_issue) updatePanel(result.analysis);
    } catch (error) {
      hideTyping();
      addErrorMessage(error.message, message);
    } finally {
      setBusy(false);
    }
  }

  // --------------------------------------------------------------- new / clear
  async function resetConversation() {
    const oldSession = state.sessionId;
    state.sessionId = newSessionId(); // a fresh session id means a fresh memory
    api(ENDPOINTS.reset, { method: "POST", body: { session_id: oldSession } }).catch(() => {});

    el.thread.querySelectorAll(".msg").forEach((node) => node.remove());
    el.welcome.hidden = false;
    resetPanel();
    el.input.value = "";
    autoGrow();
    closeDrawers();
    el.input.focus();
  }

  // ------------------------------------------------------------------ tickets
  const TICKET_STATUSES = ["Open", "In Progress", "Resolved", "Closed"];

  function field(label, content) {
    return h("div", { class: "field" }, h("p", { class: "field-label", text: label }), content);
  }

  async function updateTicketStatus(ticketId, newStatus, statusButtons) {
    statusButtons.forEach((btn) => (btn.disabled = true));
    try {
      const data = await api(ENDPOINTS.tickets + "/" + encodeURIComponent(ticketId), {
        method: "PATCH",
        body: { status: newStatus },
      });
      renderTicket(data.ticket);
      showToast("Ticket " + ticketId + " marked as " + data.ticket.status + ".");
    } catch (error) {
      showToast(error.message);
      statusButtons.forEach((btn) => (btn.disabled = false));
    }
  }

  function renderTicket(ticket) {
    state.currentTicket = ticket;
    const steps = h("ol", { class: "steps" });
    (ticket.troubleshooting_steps_attempted || []).forEach((s) => steps.append(h("li", { text: s })));

    const statusGroup = h("div", { class: "status-group", role: "group", "aria-label": "Update ticket status" });
    const statusButtons = [];
    TICKET_STATUSES.forEach((statusOption) => {
      const isActive = ticket.status === statusOption;
      const btn = h("button", {
        class: "status-btn" + (isActive ? " is-active" : ""),
        type: "button",
        "aria-pressed": isActive ? "true" : "false",
        text: statusOption,
      });
      btn.addEventListener("click", () => {
        if (ticket.status === statusOption) return;
        updateTicketStatus(ticket.ticket_id, statusOption, statusButtons);
      });
      statusButtons.push(btn);
      statusGroup.append(btn);
    });

    const metaGrid = h(
      "div",
      { class: "field-grid" },
      field("Category", h("p", { text: ticket.category })),
      field("Created", h("p", { text: formatDate(ticket.created_at) }))
    );
    if (ticket.updated_at) {
      metaGrid.append(field("Last updated", h("p", { text: formatDate(ticket.updated_at) })));
    }

    const body = [
      h(
        "div",
        { class: "ticket-top" },
        h("span", { class: "ticket-id", text: ticket.ticket_id }),
        h("span", { class: "badge status", data: { status: ticket.status }, text: ticket.status }),
        h("span", { class: "badge", data: { level: ticket.priority }, text: titleCase(ticket.priority) + " priority" })
      ),
      field("Update status", statusGroup),
      field("Issue description", h("p", { text: ticket.issue_description })),
      metaGrid,
      field("Why this priority", h("p", { text: ticket.priority_reason || "Not provided." })),
      field("Troubleshooting steps suggested so far", steps),
      field("Suggested next action", h("p", { text: ticket.suggested_next_action })),
    ];
    if (ticket.escalation_reason) body.push(field("Escalation reason", h("p", { text: ticket.escalation_reason })));
    if ((ticket.user_messages || []).length) {
      const quotes = h("div", { class: "field" });
      ticket.user_messages.forEach((m) => quotes.append(h("p", { class: "quote", text: m })));
      body.push(field("What the user reported", quotes));
    }
    el.ticketBody.replaceChildren(...body);
  }

  function ticketAsText(ticket) {
    const lines = [
      "Ticket: " + ticket.ticket_id,
      "Status: " + ticket.status,
      "Created: " + formatDate(ticket.created_at),
      "Category: " + ticket.category,
      "Priority: " + ticket.priority + " (" + (ticket.priority_reason || "no reason given") + ")",
      "",
      "Issue: " + ticket.issue_description,
      "",
      "Troubleshooting steps suggested:",
      ...(ticket.troubleshooting_steps_attempted || []).map((s, i) => i + 1 + ". " + s),
      "",
      "Suggested next action: " + ticket.suggested_next_action,
    ];
    return lines.join("\n");
  }

  function openTicket(ticket) {
    renderTicket(ticket);
    if (el.historyDialog.open) el.historyDialog.close();
    if (!el.ticketDialog.open) el.ticketDialog.showModal();
  }

  async function generateTicket() {
    if (!state.hasIssue || el.btnTicket.disabled) return;
    el.btnTicket.disabled = true;
    try {
      const data = await api(ENDPOINTS.tickets, { method: "POST", body: { session_id: state.sessionId } });
      closeDrawers();
      openTicket(data.ticket);
      showToast(data.created ? "Ticket " + data.ticket.ticket_id + " created." : "This ticket already exists.");
      if (data.created) addTicketNotice(data.ticket);
      refreshTicketCount();
    } catch (error) {
      showToast(error.message);
    } finally {
      el.btnTicket.disabled = !state.hasIssue;
    }
  }

  async function openLatestTicket(fallbackTicket) {
    try {
      const data = await api(ENDPOINTS.tickets + "/" + encodeURIComponent(fallbackTicket.ticket_id));
      openTicket(data.ticket);
    } catch (error) {
      openTicket(fallbackTicket);
    }
  }

  function addTicketNotice(ticket) {
    const view = h("button", { class: "btn btn-ghost btn-small", type: "button", text: "View ticket" });
    view.addEventListener("click", () => openLatestTicket(ticket));
    const bubble = h(
      "div",
      { class: "bubble" },
      h("p", {}, "Ticket ", h("code", { text: ticket.ticket_id }), " was created and saved. Status: Open."),
      h("div", { class: "msg-actions" }, view)
    );
    el.thread.append(h("div", { class: "msg msg-ai" }, aiAvatar(), h("div", { class: "msg-body" }, bubble)));
    scrollToBottom();
  }

  async function openHistory() {
    el.historyBody.replaceChildren(h("p", { class: "empty-state", text: "Loading tickets..." }));
    closeDrawers();
    if (!el.historyDialog.open) el.historyDialog.showModal();
    try {
      const data = await api(ENDPOINTS.tickets);
      updateTicketCount(data.tickets.length);
      if (!data.tickets.length) {
        el.historyBody.replaceChildren(
          h(
            "div",
            { class: "empty-state" },
            h("strong", { text: "No tickets yet" }),
            "Describe a problem in the chat, then choose Generate Support Ticket."
          )
        );
        return;
      }
      const list = h("div", { class: "history-list" });
      data.tickets.forEach((ticket) => {
        const item = h(
          "button",
          { class: "history-item", type: "button" },
          h(
            "div",
            { class: "row" },
            h("span", { class: "ticket-id", text: ticket.ticket_id }),
            h("span", { class: "badge status", data: { status: ticket.status }, text: ticket.status }),
            h("span", { class: "badge", data: { level: ticket.priority }, text: titleCase(ticket.priority) }),
            h("span", { class: "badge", text: ticket.category }),
            h("span", { class: "when", text: formatDate(ticket.created_at) })
          ),
          h("p", { class: "desc", text: ticket.issue_description })
        );
        item.addEventListener("click", () => openTicket(ticket));
        list.append(item);
      });
      el.historyBody.replaceChildren(list);
    } catch (error) {
      el.historyBody.replaceChildren(h("p", { class: "empty-state", text: error.message }));
    }
  }

  function updateTicketCount(count) {
    el.ticketCount.textContent = String(count);
    el.ticketCount.hidden = count === 0;
  }

  async function refreshTicketCount() {
    try {
      const data = await api(ENDPOINTS.tickets);
      updateTicketCount(data.tickets.length);
    } catch (error) {
      /* the count is optional, ignore errors */
    }
  }

  // --------------------------------------------------------------- start-up
  async function checkHealth() {
    try {
      const health = await api(ENDPOINTS.health);
      if (health.demo_mode) {
        el.banner.textContent = "Demo mode is on. Replies come from simple built-in rules, not from Gemini. Add GEMINI_API_KEY to your .env file for real AI answers.";
        el.banner.hidden = false;
        el.modelLabel.textContent = "Demo mode (no AI)";
      } else if (!health.ai_configured) {
        el.banner.textContent = "Gemini API key not found. Add GEMINI_API_KEY to your .env file, then restart the server.";
        el.banner.classList.add("is-error");
        el.banner.hidden = false;
        el.modelLabel.textContent = "AI not configured";
      } else {
        el.modelLabel.textContent = "Model: " + health.model;
      }
    } catch (error) {
      el.banner.textContent = error.message;
      el.banner.classList.add("is-error");
      el.banner.hidden = false;
      el.modelLabel.textContent = "Server unreachable";
    }
  }

  function wireEvents() {
    el.form.addEventListener("submit", (event) => {
      event.preventDefault();
      const text = el.input.value;
      if (!text.trim()) {
        showToast("Type a message first.");
        return;
      }
      el.input.value = "";
      autoGrow();
      sendMessage(text);
    });

    el.input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        el.form.requestSubmit();
      }
    });
    el.input.addEventListener("input", autoGrow);

    document.querySelectorAll(".prompt").forEach((button) => {
      button.addEventListener("click", () => sendMessage(button.dataset.prompt));
    });

    $("btnNewChat").addEventListener("click", resetConversation);
    $("btnClear").addEventListener("click", () => {
      if (window.confirm("Clear this conversation? The chat history will be removed (saved tickets are kept).")) {
        resetConversation();
      }
    });
    $("navChat").addEventListener("click", closeDrawers);
    $("navTickets").addEventListener("click", openHistory);
    el.btnTicket.addEventListener("click", generateTicket);

    $("btnMenu").addEventListener("click", () => openDrawer("nav-open"));
    $("btnDetails").addEventListener("click", () => openDrawer("details-open"));
    $("btnDetailsClose").addEventListener("click", closeDrawers);
    el.scrim.addEventListener("click", closeDrawers);

    // Dialogs: close buttons and click on the dark backdrop.
    document.querySelectorAll("dialog").forEach((dialog) => {
      dialog.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => dialog.close()));
      dialog.addEventListener("click", (event) => {
        if (event.target === dialog) dialog.close();
      });
    });

    $("btnCopyTicket").addEventListener("click", async () => {
      if (!state.currentTicket) return;
      try {
        await navigator.clipboard.writeText(ticketAsText(state.currentTicket));
        showToast("Ticket copied to clipboard.");
      } catch (error) {
        showToast("Copy is not available in this browser.");
      }
    });
  }

  wireEvents();
  checkHealth();
  refreshTicketCount();
  el.input.focus();
})();
