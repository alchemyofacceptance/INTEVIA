"use strict";
// Copy only the plain words retained on a discussion refusal.
(() => {
  for (const card of document.querySelectorAll(".attempted-submission")) {
    const source = card.querySelector(".submission-text");
    const tools = card.querySelector(".submission-tools");
    if (!source || !tools) continue;
    const button = tools.querySelector(".submission-copy");
    const tip = tools.querySelector(".copy-tip");
    const status = tools.querySelector('[role="status"]');
    if (!button || !tip || !status) continue;

    let timer;
    let hovering = false;
    let pending = false;
    const reset = () => {
      clearTimeout(timer);
      button.classList.remove("copied");
      status.textContent = "";
      tip.hidden = true;
    };
    tools.addEventListener("pointerenter", event => {
      if (event.pointerType === "touch") return;
      hovering = true;
      tip.hidden = false;
    });
    tools.addEventListener("pointerleave", () => {
      hovering = false;
      if (document.activeElement !== button) tip.hidden = true;
    });
    button.addEventListener("focus", () => { tip.hidden = false; });
    button.addEventListener("blur", () => { if (!hovering) tip.hidden = true; });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape") tip.hidden = true;
    });
    window.addEventListener("pagehide", reset);
    button.addEventListener("click", async () => {
      if (pending) return;
      reset();
      pending = true;
      try {
        await navigator.clipboard.writeText(source.textContent);
        button.classList.add("copied");
        status.textContent = "Copied";
        timer = setTimeout(reset, 1800);
      } catch {
        // A blocked clipboard leaves the exact text selected for manual copying.
        window.getSelection()?.selectAllChildren(source);
      } finally {
        pending = false;
      }
    });
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      tools.hidden = false;
    }
  }
})();
