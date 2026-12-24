"use strict";

// Server and model text is untrusted: it only ever reaches the page through textContent.
(() => {
  const REASONS = {
    no_api_key: "Live runs are not switched on in this deployment.",
    daily_budget_reached:
      "The demo's daily spending cap has been reached; live runs resume tomorrow (UTC).",
    visitor_limit_reached: "You have used your live runs for this hour.",
    busy: "Too many live runs are in progress; try again in a moment.",
    store_unavailable: "The run log cannot be reached, so live runs are paused.",
    live_run_failed: "The live run failed, so this is the stored run for this sample.",
  };
  const GENERIC_ERROR = "Something went wrong. Please try again.";
  const FIELDS = [
    ["document_type", "Document type"],
    ["vendor_name", "Vendor"],
    ["document_number", "Document number"],
    ["customer_name", "Customer"],
    ["job_reference", "Job reference"],
    ["issue_date", "Issue date"],
    ["due_date", "Due date"],
    ["currency", "Currency"],
    ["subtotal", "Subtotal"],
    ["tax", "Tax"],
    ["total", "Total"],
    ["notes", "Notes"],
  ];
  const CHECKS = {
    lines_sum_to_subtotal: "Lines add up to the subtotal",
    line_amounts: "Each line's amount",
    total_adds_up: "Subtotal plus tax is the total",
    due_after_issue: "Due date after issue date",
    issue_date_plausible: "Issue date is plausible",
    currency_known: "Known currency",
  };
  // The only places a document may be loaded from.
  const DOCUMENT_URL = /^\/(documents|sample-documents)\/[a-z0-9-]+$/;

  const form = document.getElementById("extract-form");
  const own = document.getElementById("own-fields");
  const picker = document.getElementById("file");
  const button = document.getElementById("run");
  const result = document.getElementById("result");

  const selectedSample = () => form.querySelector('input[name="sample"]:checked').value;

  function showChoice() {
    own.hidden = own.disabled = selectedSample() !== "";
  }

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  const banner = (text, kind) => el("p", text, `banner banner-${kind}`);
  const words = (value) => value.replaceAll("_", " ");

  function definitions(pairs, className) {
    const list = el("dl", undefined, className);
    for (const [term, value] of pairs) {
      const item = el("div");
      const description = el("dd");
      description.append(value);
      item.append(el("dt", term), description);
      list.append(item);
    }
    return list;
  }

  function modeText(data) {
    if (data.mode === "live") return "Live run: this answer was just produced by the model.";
    let text;
    if (data.mode === "unavailable") {
      text =
        "Live runs are not available right now, so your file was not stored or sent to the model. " +
        "Choose a sample to see a stored run.";
    } else if (data.stored_run_source === "example") {
      text =
        "Stored example: this output was written by hand to show the format. " +
        "It did not come from the model.";
    } else {
      text = "Replay: this is a stored earlier model run for this sample, not a new one.";
    }
    return `${text} ${REASONS[data.reason] ?? ""}`.trim();
  }

  function preview(file) {
    const column = el("div", undefined, "document");
    column.append(el("h2", "Document"));
    if (!DOCUMENT_URL.test(file.url)) return column;
    if (file.media_type === "application/pdf") {
      const link = el("a", "Open the PDF", "tap");
      link.href = file.url;
      column.append(el("p", `PDF, ${file.pages} ${file.pages === 1 ? "page" : "pages"}`), link);
    } else {
      const image = el("img");
      image.src = file.url;
      image.alt = "The document that was read";
      column.append(image);
    }
    return column;
  }

  function lines(items) {
    if (items.length === 0) return el("p", "No line items");
    const table = el("table", undefined, "records");
    const headings = ["Description", "Qty", "Unit price", "Amount"];
    const head = el("thead");
    const headRow = el("tr");
    for (const heading of headings) headRow.append(el("th", heading));
    head.append(headRow);
    const body = el("tbody");
    for (const item of items) {
      const row = el("tr");
      const values = [item.description, item.quantity, item.unit_price, item.amount];
      values.forEach((value, index) => {
        const cell = el("td", value ?? "not found");
        cell.dataset.label = headings[index];
        row.append(cell);
      });
      body.append(row);
    }
    table.append(el("caption", "Line items"), head, body);
    return table;
  }

  function checkList(checks) {
    const list = el("ul", undefined, "checks");
    for (const check of checks) {
      const [state, mark] =
        check.passed === true
          ? ["passed", "Passed"]
          : check.passed === false
            ? ["failed", "Failed"]
            : ["unknown", "Not checkable"];
      const item = el("li", undefined, `check-${state}`);
      item.append(
        el("span", mark, "mark-word"),
        " ",
        el("strong", CHECKS[check.name] ?? words(check.name)),
        el("span", check.detail, "meaning"),
      );
      list.append(item);
    }
    return list;
  }

  function fields(data) {
    const column = el("div", undefined, "fields");
    column.append(el("h2", "Fields"));
    if (!data.result) {
      column.append(el("p", `This run did not produce a result (${data.error_code}).`));
      return column;
    }
    const pairs = FIELDS.map(([name, label]) => {
      const value = data.result[name];
      if (value === null) return [label, el("span", "not found", "missing")];
      return [label, name === "document_type" ? words(value) : value];
    });
    column.append(definitions(pairs, "scalars"), lines(data.result.line_items));
    if (data.result.unreadable.length > 0) {
      const list = el("ul");
      for (const name of data.result.unreadable) list.append(el("li", words(name)));
      column.append(el("h3", "Could not be read for sure"), list);
    }
    column.append(el("h3", "Checks"), checkList(data.checks));
    return column;
  }

  function figures(data) {
    let title = "Figures for this run";
    if (data.mode === "replay") {
      if (data.stored_run_source === "example") {
        return [el("p", "No figures: this example was not run.")];
      }
      title = `Figures of the stored run, recorded ${data.stored_run_recorded_on}`;
    }
    const usage = data.usage ?? {};
    const pairs = [
      ["Model", data.model],
      ["Input tokens", usage.input_tokens],
      ["Output tokens", usage.output_tokens],
      ["Cost (USD)", data.cost_usd === null ? null : `$${data.cost_usd}`],
      ["Latency", data.latency_ms === null ? null : `${data.latency_ms} ms`],
    ].filter(([, value]) => value !== null && value !== undefined);
    return [el("h3", title), definitions(pairs, "figures")];
  }

  function render(data) {
    if (data.error_code === "too_many_tokens") {
      return [banner("This document is larger than the demo allows.", "error")];
    }
    // No document: the run stopped before the model was asked, so there is no answer to show.
    if (data.mode === "live" && !data.document) {
      return [banner(`This run did not produce a result (${data.error_code}).`, "error")];
    }
    const nodes = [banner(modeText(data), data.mode)];
    if (data.mode !== "unavailable") {
      const columns = el("div", undefined, "doc-layout");
      columns.append(preview(data.document), fields(data));
      nodes.push(columns, ...figures(data));
    }
    return nodes;
  }

  async function errorText(response) {
    if (response.status === 429) {
      const wait = response.headers.get("Retry-After");
      return wait
        ? `Too many requests. Try again in ${wait} seconds.`
        : "Too many requests. Try again shortly.";
    }
    if (response.status === 413) return "The file is larger than 5 MB.";
    if (response.status === 422) {
      const body = await response.json();
      if (body.detail === "rejected") return body.message;
    }
    return GENERIC_ERROR;
  }

  function requestOptions() {
    const sample = selectedSample();
    if (sample) {
      return {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sample_id: sample }),
      };
    }
    // The browser writes the multipart content type, with its boundary.
    const body = new FormData();
    body.append("file", picker.files[0]);
    return { method: "POST", body };
  }

  async function run() {
    if (!selectedSample() && picker.files.length === 0) {
      return [banner("Choose a file first.", "error")];
    }
    let response;
    try {
      response = await fetch("/api/extract", requestOptions());
    } catch {
      return [banner("Could not reach the server. Check your connection and try again.", "error")];
    }
    try {
      if (!response.ok) return [banner(await errorText(response), "error")];
      return render(await response.json());
    } catch {
      return [banner(GENERIC_ERROR, "error")];
    }
  }

  form.addEventListener("change", showChoice);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (button.disabled) return;
    button.disabled = true;
    button.textContent = "Reading\u2026";
    result.replaceChildren();

    result.replaceChildren(...(await run()));

    button.disabled = false;
    button.textContent = "Extract fields";
    // Disabling the button dropped the focus; give it back to keyboard users.
    if (document.activeElement === document.body) button.focus({ preventScroll: true });
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    result.scrollIntoView({ behavior: still ? "auto" : "smooth", block: "nearest" });
  });

  // The browser may have restored an earlier choice.
  showChoice();
  button.disabled = false;
})();
