"use strict";

// Everything from the server reaches the page through textContent only.
(() => {
  const GENERIC_ERROR = "Something went wrong. Please try again.";
  const COLUMNS = {
    jobs: [
      ["id", "Id"],
      ["scheduled_for", "Date"],
      ["status", "Status"],
      ["category", "Category"],
      ["description", "Description"],
    ],
    customers: [
      ["id", "Id"],
      ["name", "Name"],
      ["town", "Town"],
      ["open_jobs", "Open jobs"],
    ],
  };

  const form = document.getElementById("tool-form");
  const tool = document.getElementById("tool");
  const callButton = document.getElementById("call");
  const callResult = document.getElementById("call-result");
  const proofButton = document.getElementById("proof");
  const proofResult = document.getElementById("proof-result");

  const words = (value) => String(value).replaceAll("_", " ");

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  const banner = (text) => el("p", text, "banner banner-error");
  const json = (value) => el("pre", JSON.stringify(value, null, 2), "code");

  function showArguments() {
    for (const set of form.querySelectorAll("[data-tool]")) {
      set.hidden = set.disabled = set.dataset.tool !== tool.value;
    }
  }

  function argumentsOfForm() {
    const values = {};
    for (const input of form.querySelector(`[data-tool="${tool.value}"]`).elements) {
      if (!input.name || input.value === "") continue;
      values[input.name] = input.type === "number" ? Number(input.value) : input.value;
    }
    return values;
  }

  // Stacked on a narrow screen, where each cell shows its column's name.
  function table(title, rows, columns) {
    const node = el("table", undefined, "records");
    const head = el("tr");
    for (const [, label] of columns) {
      const cell = el("th", label);
      cell.scope = "col";
      head.append(cell);
    }
    const thead = el("thead");
    thead.append(head);
    const body = el("tbody");
    for (const row of rows) {
      const line = el("tr");
      for (const [key, label] of columns) {
        const cell = el("td", words(row[key] ?? ""));
        if (key === "id") cell.textContent = row[key];
        cell.dataset.label = label;
        line.append(cell);
      }
      body.append(line);
    }
    node.append(el("caption", `${title} (${rows.length})`), thead, body);
    return node;
  }

  function tables(content) {
    const nodes = [];
    for (const [key, columns] of Object.entries(COLUMNS)) {
      if (Array.isArray(content?.[key])) {
        nodes.push(table(key === "jobs" ? "Jobs" : "Customers", content[key], columns));
      }
    }
    return nodes;
  }

  function renderCall(data) {
    const nodes = [];
    if (data.is_error) nodes.push(banner("The tool answered with an error."));
    else if (data.result.structuredContent?.found === false) nodes.push(el("p", "Not found."));
    nodes.push(el("p", `Answered in ${data.duration_ms} ms.`, "hint"));
    nodes.push(...tables(data.result.structuredContent));
    nodes.push(el("h3", "Request (JSON-RPC)"), json(data.request));
    nodes.push(el("h3", "Result"), json(data.result));
    return nodes;
  }

  function verdict(attempt) {
    if (!attempt.as_expected) return "NOT as expected";
    return attempt.refused ? "Refused, as expected" : "Allowed, as expected";
  }

  function renderProof(data) {
    const expected = data.attempts.filter((attempt) => attempt.as_expected).length;
    const list = el("ul", undefined, "attempts");
    for (const attempt of data.attempts) {
      const item = el("li", undefined, "card");
      const kind = attempt.as_expected ? (attempt.refused ? "approved" : "pending") : "rejected";
      const outcome = attempt.refused
        ? `SQLSTATE ${attempt.sqlstate} ${attempt.condition}: ${attempt.explanation}`
        : `Rows returned or counted: ${attempt.rows ?? "not counted"}.`;
      item.append(
        el("p", verdict(attempt), `badge badge-${kind}`),
        el("h3", attempt.title),
        el("pre", attempt.statement, "code"),
        el("p", outcome),
      );
      list.append(item);
    }
    return [el("p", `${expected} of ${data.attempts.length} as expected.`), list];
  }

  async function errorText(response) {
    if (response.status === 429) return "Too many requests. Try again shortly.";
    if (response.status === 422) {
      const [first] = (await response.json()).detail;
      return `${words(first.loc.at(-1))}: ${first.msg}`;
    }
    if (response.status === 504) return "The call took too long. Try again shortly.";
    if (response.status === 503) {
      const { detail } = await response.json();
      return detail === "busy" ? "Busy. Try again in a moment." : detail;
    }
    return GENERIC_ERROR;
  }

  async function post(path, payload, render) {
    let response;
    try {
      response = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } catch {
      return [banner("Could not reach the server. Check your connection and try again.")];
    }
    try {
      if (!response.ok) return [banner(await errorText(response))];
      return render(await response.json());
    } catch {
      return [banner(GENERIC_ERROR)];
    }
  }

  async function run(button, output, request) {
    if (button.disabled) return;
    const label = button.textContent;
    button.disabled = true;
    button.textContent = "Running\u2026";
    output.replaceChildren();

    output.replaceChildren(...(await request()));

    button.disabled = false;
    button.textContent = label;
    // Disabling the button dropped the focus; give it back to keyboard users.
    if (document.activeElement === document.body) button.focus({ preventScroll: true });
  }

  tool.addEventListener("change", showArguments);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const payload = {
      tenant: document.getElementById("tenant").value,
      tool: tool.value,
      arguments: argumentsOfForm(),
    };
    run(callButton, callResult, () => post("/api/mcp-demo/call", payload, renderCall));
  });
  proofButton.addEventListener("click", () => {
    run(proofButton, proofResult, () => post("/api/mcp-demo/proof", {}, renderProof));
  });

  // The browser may have restored an earlier choice.
  showArguments();
  callButton.disabled = false;
  proofButton.disabled = false;
})();
