"use strict";

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const icon = (name) => {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
};
const text = (tag, content, className) => {
  const node = document.createElement(tag);
  node.textContent = content;
  if (className) node.className = className;
  return node;
};
function renderAnswer(content) {
  const fragment = document.createDocumentFragment();
  let start = 0;
  for (const match of content.matchAll(/\*\*([^*]+)\*\*/g)) {
    fragment.append(
      document.createTextNode(content.slice(start, match.index)),
      text("strong", match[1]),
    );
    start = match.index + match[0].length;
  }
  fragment.append(document.createTextNode(content.slice(start)));
  return fragment;
}
const STORAGE_KEY = "airline-atlas-history-v1";
let history = [];
try {
  history = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || "[]");
  if (!Array.isArray(history)) history = [];
} catch {
  history = [];
}
let activeRun = null,
  page = 0,
  selectedRating = null,
  ready = false,
  busy = false;
const PAGE_SIZE = 20;

function saveHistory() {
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(history));
  } catch {
    /* History still works in memory. */
  }
  renderHistory();
}

function setView(name) {
  $$(".view").forEach((view) => {
    view.hidden = view.id !== `${name}-view`;
  });
  $$("[data-view]").forEach((button) => {
    const active = button.dataset.view === name;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
}

function formatTime(value) {
  return new Date(value).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function renderHistory() {
  $("#history-count").textContent = history.length;
  $("#recent-list").replaceChildren();
  $("#history-list").replaceChildren();
  $("#clear-history").disabled = history.length === 0;
  if (!history.length) {
    $("#recent-list").append(text("p", "Your questions will appear here."));
    const empty = text("div", "", "empty-state");
    empty.append(
      icon("clock"),
      text("h2", "Your exploration starts with a question."),
      text("p", "Ask your data, and your answers will appear here."),
    );
    $("#history-list").append(empty);
    return;
  }
  history.forEach((run, index) => {
    if (index < 7) {
      const recent = text("button", run.question, "recent-question");
      recent.type = "button";
      recent.title = run.question;
      recent.addEventListener("click", () => openRun(run));
      $("#recent-list").append(recent);
    }
    const card = text("button", "", "history-card");
    card.type = "button";
    card.append(
      text("strong", run.question),
      text(
        "span",
        `${formatTime(run.created_at)} · ${run.approach === "few-shot" ? "Guided by examples" : "Standard"} · ${run.elapsed_seconds}s`,
      ),
    );
    card.addEventListener("click", () => openRun(run));
    $("#history-list").append(card);
  });
}

function renderTable() {
  const result = activeRun.result;
  $("#result-table").replaceChildren();
  if (!result.rows.length) {
    $("#result-table").append(
      text(
        "div",
        "No matching records were found for this question.",
        "empty-results",
      ),
    );
    $("#table-page").textContent = "0 rows";
    $("#previous-page").disabled = true;
    $("#next-page").disabled = true;
    return;
  }
  const table = document.createElement("table");
  const caption = text("caption", "Data returned for your question", "sr-only");
  const head = document.createElement("thead"),
    headRow = document.createElement("tr");
  const numberHeader = text("th", "#");
  numberHeader.scope = "col";
  headRow.append(numberHeader);
  result.columns.forEach((column) => {
    const cell = text("th", column);
    cell.scope = "col";
    headRow.append(cell);
  });
  head.append(headRow);
  const body = document.createElement("tbody");
  const start = page * PAGE_SIZE;
  result.rows.slice(start, start + PAGE_SIZE).forEach((row, i) => {
    const tr = document.createElement("tr");
    tr.append(text("td", start + i + 1, "row-index"));
    row.forEach((value) => {
      let rendered = value;
      if (value === null) rendered = "NULL";
      else if (typeof value === "object") rendered = JSON.stringify(value);
      const td = text(
        "td",
        rendered,
        value === null
          ? "null-cell"
          : typeof value === "number"
            ? "number-cell"
            : "",
      );
      td.title = String(rendered);
      tr.append(td);
    });
    body.append(tr);
  });
  table.append(caption, head, body);
  $("#result-table").append(table);
  $("#table-page").textContent =
    `${start + 1}–${Math.min(start + PAGE_SIZE, result.rows.length)} of ${result.rows.length} rows`;
  $("#previous-page").disabled = page === 0;
  $("#next-page").disabled = (page + 1) * PAGE_SIZE >= result.rows.length;
}

function openRun(run, scroll = true) {
  activeRun = run;
  page = 0;
  selectedRating = null;
  setView("ask");
  $("#answer-panel").hidden = false;
  $("#suggestions").hidden = true;
  $("#request-error").hidden = true;
  $("#answer-heading").textContent = run.question;
  $("#answer-text").replaceChildren(renderAnswer(run.answer));
  $("#answer-status").textContent =
    run.status === "clarification"
      ? "A little more detail is needed"
      : "Answer ready";
  $("#answer-time").textContent =
    `${run.elapsed_seconds}s · ${formatTime(run.created_at)}`;
  const warnings = [];
  if (run.warning) warnings.push(run.warning);
  if (run.result?.truncated)
    warnings.push(
      `Showing the first ${run.result.rows.length} rows. More matching rows exist; narrow your question for a complete result.`,
    );
  $("#answer-warning").hidden = warnings.length === 0;
  $("#answer-warning").textContent = warnings.join(" ");
  $("#results-section").hidden = !run.result;
  if (run.result) {
    $("#row-count").textContent =
      `${run.result.rows.length} ${run.result.rows.length === 1 ? "row" : "rows"}${run.result.truncated ? " shown" : ""}`;
    $("#download-csv").href = `/api/runs/${encodeURIComponent(run.id)}/csv`;
    renderTable();
  }
  $("#query-details").open = false;
  $("#sql-code").textContent =
    run.sql || "No query was executed. Please clarify the question above.";
  $("#copy-sql").disabled = !run.sql;
  $("#query-explanation").textContent = run.explanation;
  $("#run-metadata").textContent =
    `${run.model} · ${run.approach === "few-shot" ? "Guided by examples" : "Standard"} · ${run.usage.input_tokens.toLocaleString()} input / ${run.usage.output_tokens.toLocaleString()} output tokens · Dataset clock: ${run.reference_time}`;
  $("#feedback-form").hidden = true;
  $("#feedback-note").value = "";
  $("#feedback-message").hidden = !run.feedbackSaved;
  $("#feedback-message").textContent =
    "Thank you. Your feedback has been saved.";
  $$(".feedback-button").forEach((button) => {
    button.disabled = Boolean(run.feedbackSaved);
    button.classList.remove("selected");
    button.setAttribute("aria-pressed", "false");
  });
  if (scroll)
    $("#answer-panel").scrollIntoView({ behavior: "smooth", block: "start" });
}

function setBusy(value) {
  busy = value;
  $("#loading").hidden = !value;
  $("#question-form").setAttribute("aria-busy", String(value));
  $$(
    "#question-form button, #question-form textarea, #question-form select, #question-form input, .suggestion",
  ).forEach((node) => {
    node.disabled = value;
  });
  $("#ask-button").disabled = value || !ready;
  $("#ask-button span").textContent = value ? "Working…" : "Ask data";
}

async function requestJSON(url, options = {}) {
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error(
      "The app could not be reached. Check the local server, then try again.",
    );
  }
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error(
      "The app returned an unexpected response. Please try again.",
    );
  }
  if (!response.ok)
    throw new Error(data.error || "Something went wrong. Please try again.");
  return data;
}

function renderSchema(objects) {
  $("#schema-list").replaceChildren();
  Object.entries(objects).forEach(([name, object]) => {
    const details = text("details", "", "schema-card");
    const summary = document.createElement("summary");
    summary.append(
      icon("data"),
      text("span", name),
      text("small", `${object.kind} · ${object.columns.length} fields`),
    );
    const columns = text("div", "", "schema-columns");
    object.columns.forEach((column) => {
      const row = text("div", "", "schema-column");
      row.append(text("span", column.name), text("span", column.type));
      columns.append(row);
      if (column.description)
        columns.append(text("p", column.description, "schema-description"));
    });
    details.append(summary, columns);
    $("#schema-list").append(details);
  });
}

async function loadStatus() {
  ready = false;
  $("#ask-button").disabled = true;
  $("#connection").className = "connection";
  $("#connection-text").textContent = "Checking connection";
  try {
    const data = await requestJSON("/api/status");
    $("#connection").classList.add("connected");
    $("#connection-text").textContent = "Read-only connection";
    $("#flight-count").textContent = data.flights.toLocaleString();
    $("#booking-count").textContent = new Intl.NumberFormat(undefined, {
      notation: "compact",
      maximumFractionDigits: 2,
    }).format(data.bookings);
    $("#booking-count").title = `${data.bookings.toLocaleString()} bookings`;
    $("#reference-date").textContent = new Date(
      data.reference_time,
    ).toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
      timeZone: "UTC",
    });
    renderSchema(data.objects);
    $("#dataset-scope").hidden = !data.dataset_scope;
    $("#dataset-scope").textContent = data.dataset_scope || "";
    ready = data.api_configured;
    $("#setup-message").hidden = ready;
    if (!ready)
      $("#setup-message").textContent =
        `The dataset is connected. Ask the app owner to configure the ${data.provider_label} API key (${data.api_key_name}) and reload this page.`;
  } catch (error) {
    $("#connection").classList.add("unavailable");
    $("#connection-text").textContent = "Database unavailable";
    $("#setup-message").hidden = false;
    $("#setup-message").replaceChildren(text("span", error.message));
    const retry = text("button", "Check again", "text-button");
    retry.type = "button";
    retry.addEventListener("click", loadStatus);
    $("#setup-message").append(retry);
    $("#schema-list").replaceChildren(
      text("p", "Connect the database to browse available tables.", "muted"),
    );
  }
  $("#ask-button").disabled = !ready || busy;
}

$("#question-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = $("#question").value.trim();
  if (busy || !ready || !question) return;
  setView("ask");
  $("#request-error").hidden = true;
  $("#answer-panel").hidden = true;
  $("#suggestions").hidden = true;
  setBusy(true);
  try {
    const run = await requestJSON("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question,
        approach: $("#approach").value,
        max_rows: Number($("#max-rows").value),
        summarize: $("#summarize").checked,
      }),
    });
    history.unshift(run);
    history = history.slice(0, 20);
    saveHistory();
    openRun(run);
  } catch (error) {
    $("#request-error").textContent = error.message;
    $("#request-error").hidden = false;
    $("#suggestions").hidden = false;
  } finally {
    setBusy(false);
  }
});

$$(".suggestion").forEach((button) =>
  button.addEventListener("click", () => {
    $("#question").value = button.dataset.question;
    $("#question").focus();
    $("#question-form").scrollIntoView({ behavior: "smooth", block: "center" });
  }),
);
$$("[data-view]").forEach((button) =>
  button.addEventListener("click", () => setView(button.dataset.view)),
);
$("#previous-page").addEventListener("click", () => {
  if (page > 0) {
    page--;
    renderTable();
  }
});
$("#next-page").addEventListener("click", () => {
  if ((page + 1) * PAGE_SIZE < activeRun.result.rows.length) {
    page++;
    renderTable();
  }
});
$("#clear-history").addEventListener("click", () => {
  history = [];
  saveHistory();
});
$("#new-question").addEventListener("click", () => {
  if (busy) return;
  $("#answer-panel").hidden = true;
  $("#request-error").hidden = true;
  $("#suggestions").hidden = false;
  $("#question").value = "";
  $("#question").focus();
  $("#question-form").scrollIntoView({ behavior: "smooth", block: "center" });
});
$("#help-button").addEventListener("click", () =>
  $("#help-dialog").showModal(),
);
$("#close-help").addEventListener("click", () => $("#help-dialog").close());
$("#help-dialog").addEventListener("click", (event) => {
  if (event.target === $("#help-dialog") && event.offsetX < 0)
    $("#help-dialog").close();
});

$("#copy-sql").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(activeRun.sql);
    $("#copy-sql").replaceChildren(
      icon("check"),
      document.createTextNode("Copied"),
    );
  } catch {
    $("#copy-sql").textContent = "Select SQL to copy";
  }
  setTimeout(
    () =>
      $("#copy-sql").replaceChildren(
        icon("copy"),
        document.createTextNode("Copy SQL"),
      ),
    2000,
  );
});

$$(".feedback-button").forEach((button) =>
  button.addEventListener("click", () => {
    selectedRating = button.dataset.rating;
    $$(".feedback-button").forEach((other) => {
      const selected = other === button;
      other.classList.toggle("selected", selected);
      other.setAttribute("aria-pressed", String(selected));
    });
    $("#feedback-form").hidden = false;
    $("#feedback-note").focus();
  }),
);
$("#feedback-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!activeRun || !selectedRating) return;
  $("#feedback-submit").disabled = true;
  try {
    await requestJSON("/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        run_id: activeRun.id,
        rating: selectedRating,
        note: $("#feedback-note").value,
      }),
    });
    activeRun.feedbackSaved = true;
    saveHistory();
    $("#feedback-form").hidden = true;
    $$(".feedback-button").forEach((button) => {
      button.disabled = true;
    });
    $("#feedback-message").textContent =
      "Thank you. Your feedback has been saved.";
    $("#feedback-message").hidden = false;
  } catch (error) {
    $("#feedback-message").textContent = error.message;
    $("#feedback-message").hidden = false;
  } finally {
    $("#feedback-submit").disabled = false;
  }
});

function updateSettingsLabel() {
  $("#settings-label").textContent =
    `${$("#approach").value === "few-shot" ? "With examples" : "Standard"} · up to ${$("#max-rows").value} rows`;
}
$("#approach").addEventListener("change", updateSettingsLabel);
$("#max-rows").addEventListener("change", updateSettingsLabel);
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    setView("ask");
    $("#question").focus();
  }
  if (
    (event.metaKey || event.ctrlKey) &&
    event.key === "Enter" &&
    document.activeElement === $("#question")
  ) {
    event.preventDefault();
    $("#question-form").requestSubmit();
  }
});

renderHistory();
loadStatus();
