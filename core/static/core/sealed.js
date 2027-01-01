(() => {
  const panel = document.getElementById("sealed-words");
  if (!panel) return;
  const waiting = document.getElementById("sealed-waiting");
  const refused = document.getElementById("sealed-refused");
  let closed = false;
  let checking = false;
  function closeRecord() {
    closed = true;
    clearInterval(timer);
    panel.querySelectorAll("input,textarea").forEach(field => {
      field.value = "";
      field.defaultValue = "";
    });
    panel.replaceChildren();
    waiting.hidden = refused.hidden = true;
    document.getElementById("sealed-closed").hidden = false;
  }
  // Only INTEVIA's own refusal clears the words. A check that gets no answer hides them until one comes.
  async function check() {
    if (closed || checking || document.hidden) return;
    checking = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    let answer = 0;
    try {
      answer = (await fetch(panel.dataset.check, {
        cache: "no-store", redirect: "error", signal: controller.signal,
        headers: {"X-Board-Reader": panel.dataset.reader}
      })).status;
    } catch { /* No answer. */ }
    clearTimeout(timeout);
    checking = false;
    if (closed) return;
    if (answer === 403 || answer === 404) closeRecord();
    else if (!document.hidden) panel.hidden = !(waiting.hidden = answer === 204);
  }
  // A refused save would replace the page, and the words with it. The form's own request number makes a second press safe.
  const form = panel.dataset.words && panel.querySelector("form");
  if (form) form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    refused.hidden = true;
    try {
      const answer = await fetch(location.href, {
        method: "POST", body: new URLSearchParams(new FormData(form)), cache: "no-store", credentials: "same-origin"
      });
      if (answer.ok && answer.redirected && new URL(answer.url).pathname === panel.dataset.words) {
        location.assign(panel.dataset.words);
        return;
      }
    } catch { /* No answer. The words may have arrived. */ }
    button.disabled = false;
    refused.hidden = false;
    refused.focus();
  });
  const timer = setInterval(check, 15000);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) panel.hidden = true;
    else check();
  });
  window.addEventListener("pagehide", closeRecord);
  window.addEventListener("pageshow", event => {
    if (event.persisted) location.reload();
  });
})();
