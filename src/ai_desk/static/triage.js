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
  const FIELDS = {
    channel: "Channel",
    subject: "Subject",
    body: "Message",
    customer_email: "Email",
  };

  const form = document.getElementById("triage-form");
  const own = document.getElementById("own-fields");
  const message = document.getElementById("body");
  const button = document.getElementById("run");
  const result = document.getElementById("result");

  const selectedSample = () => form.querySelector('input[name="sample"]:checked').value;

  function showChoice() {
    const sample = selectedSample();
    own.hidden = own.disabled = sample !== "";
    for (const preview of form.querySelectorAll("[data-sample]")) {
      preview.hidden = preview.dataset.sample !== sample;
    }
  }

  function countCharacters() {
    document.getElementById("body-count").textContent =
      `${message.value.length} / ${message.maxLength} characters`;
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
        "Live runs are not available right now, so your own text was not sent to the model. " +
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

  function verdict(triage) {
    const draft = el("div", undefined, "draft");
    draft.append(
      el("h3", "Draft reply \u2014 waiting for approval, not sent"),
      el("p", triage.draft_reply, "text"),
    );
    return [
      definitions(
        [
          ["Category", words(triage.category)],
          ["Urgency", el("span", triage.urgency, `urgency urgency-${triage.urgency}`)],
          ["Needs a person", triage.needs_human ? "yes" : "no"],
          ["Suggested action", words(triage.suggested_action)],
        ],
        "verdict",
      ),
      el("h3", "Summary"),
      el("p", triage.summary, "text"),
      draft,
    ];
  }

  function lookups(data) {
    const nodes = [
      el("p", `Customer on file: ${data.customer_known ? "yes" : "no"}`),
      el("h3", "Lookups"),
    ];
    if (data.tool_calls.length === 0) return [...nodes, el("p", "No lookups")];
    const list = el("ul");
    for (const call of data.tool_calls) {
      list.append(el("li", call.is_error ? `${call.name} (error)` : call.name));
    }
    return [...nodes, list];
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
      ["Cache read tokens", usage.cache_read_input_tokens],
      ["Cost (USD)", data.cost_usd === null ? null : `$${data.cost_usd}`],
      ["Latency", data.latency_ms === null ? null : `${data.latency_ms} ms`],
    ].filter(([, value]) => value !== null && value !== undefined);
    return [el("h3", title), definitions(pairs, "figures")];
  }

  function render(data) {
    const nodes = [banner(modeText(data), data.mode)];
    if (data.mode !== "unavailable") {
      if (data.status === "refused" || data.status === "error") {
        nodes.push(el("p", `This run did not produce a result (${data.error_code}).`));
      } else {
        nodes.push(...verdict(data.result));
      }
      nodes.push(...lookups(data), ...figures(data));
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
    if (response.status === 422) {
      const [first] = (await response.json()).detail;
      const field = FIELDS[first.loc.at(-1)];
      const problem = first.msg.replace(/^Value error, /, "");
      return field ? `${field}: ${problem}` : problem;
    }
    return GENERIC_ERROR;
  }

  function payload() {
    const sample = selectedSample();
    if (sample) return { sample_id: sample };
    return {
      inquiry: {
        channel: document.getElementById("channel").value,
        subject: document.getElementById("subject").value,
        body: message.value,
        customer_email: document.getElementById("email").value.trim() || null,
      },
    };
  }

  async function run() {
    let response;
    try {
      response = await fetch("/api/triage", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload()),
      });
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
  message.addEventListener("input", countCharacters);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (button.disabled) return;
    button.disabled = true;
    button.textContent = "Running\u2026";
    result.replaceChildren();

    result.replaceChildren(...(await run()));

    button.disabled = false;
    button.textContent = "Run triage";
    // Disabling the button dropped the focus; give it back to keyboard users.
    if (document.activeElement === document.body) button.focus({ preventScroll: true });
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    result.scrollIntoView({ behavior: still ? "auto" : "smooth", block: "nearest" });
  });

  // The browser may have restored an earlier choice and text.
  showChoice();
  countCharacters();
  button.disabled = false;
})();
