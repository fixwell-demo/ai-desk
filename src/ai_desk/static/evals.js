"use strict";

// The detail of a chart mark, on hover and on keyboard focus. Nothing on the page depends on it:
// every value is also in a label or a table.
(() => {
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;

  function show(mark) {
    const figure = mark.closest("figure");
    const { value, label, detail } = mark.dataset;
    const nodes = [
      ["strong", value],
      ["span", label],
      ["span", detail],
    ].map(([tag, text]) => {
      const node = document.createElement(tag);
      node.textContent = text;
      return node;
    });
    tip.replaceChildren(...nodes);
    figure.append(tip);
    tip.style.left = tip.style.top = "0px";
    tip.hidden = false;

    // Below the mark, or above it where the screen ends; never past the figure's sides.
    const frame = figure.getBoundingClientRect();
    const box = mark.getBoundingClientRect();
    const left = box.left + box.width / 2 - frame.left - tip.offsetWidth / 2;
    const fits = box.bottom + tip.offsetHeight + 4 <= window.innerHeight;
    const top = fits ? box.bottom + 4 : box.top - tip.offsetHeight - 4;
    tip.style.left = `${Math.max(0, Math.min(left, frame.width - tip.offsetWidth - 2))}px`;
    tip.style.top = `${top - frame.top}px`;
  }

  function hide() {
    tip.hidden = true;
  }

  for (const mark of document.querySelectorAll(".mark")) {
    mark.addEventListener("pointerenter", () => show(mark));
    mark.addEventListener("focus", () => show(mark));
    mark.addEventListener("blur", hide);
    // A finger leaves as soon as it lifts: what was tapped stays shown while it has the focus.
    mark.addEventListener("pointerleave", () => {
      if (document.activeElement !== mark) hide();
    });
  }
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hide();
  });
})();
