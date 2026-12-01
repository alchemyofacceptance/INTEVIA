// Remember this reader's forum display choices on this device.
"use strict";
(() => {
  const forum = document.querySelector("[data-forum-reader]");
  if (!forum?.dataset.forumReader) return;
  const groups = [...forum.querySelectorAll("details.forum-group")];
  const address = new URL(window.location.href);

  let hasSize = false;
  let restoreSize = false;

  for (const group of groups) {
    const key = "intevia.forum." + forum.dataset.forumReader + "." + group.id;
    const form = group.querySelector("form[data-list-size]");
    const select = form?.querySelector("select");
    try {
      group.open = localStorage.getItem(key + ".closed") !== "1";
      if (select && !address.searchParams.has(select.name) && !address.searchParams.has(group.dataset.pageKey)) {
        const stored = localStorage.getItem(key + ".size");
        const valid = [...select.options].some(option => option.value === stored);
        address.searchParams.set(select.name, valid ? stored : select.value);
        hasSize = true;
        if (valid && stored !== select.value) restoreSize = true;
      }
    } catch { /* Native disclosures and GET forms work without storage. */ }
    group.addEventListener("toggle", () => {
      try {
        if (group.open) localStorage.removeItem(key + ".closed");
        else localStorage.setItem(key + ".closed", "1");
      } catch { /* This visit's open state is still available. */ }
    });
    if (select) {
      form.addEventListener("submit", () => {
        try { localStorage.setItem(key + ".size", select.value); } catch { /* The URL still records the choice. */ }
      });
    }
  }
  if (restoreSize) window.location.replace(address);
  else if (hasSize) window.history.replaceState(window.history.state, "", address);
})();
