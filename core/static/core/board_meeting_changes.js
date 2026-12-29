// A change check never replaces the meeting or its forms.
(() => {
  const root = document.querySelector("[data-meeting-changes]");
  if (!root) return;
  const notice = root.querySelector("[data-change-notice]");
  const check = root.querySelector("a");
  let timer, request, stopped = false, dirty = false;
  document.addEventListener("input", event => {
    if (event.target.closest("main form")) dirty = true;
  });
  document.addEventListener("change", event => {
    if (event.target.closest("main form")) dirty = true;
  });
  check.addEventListener("click", event => {
    const form = document.querySelector("[data-report-form]");
    if (form && form.elements.reason.value && typeof form.requestSubmit === "function") {
      event.preventDefault();
      form.requestSubmit(form.querySelector("[name=refresh]"));
      return;
    }
    const vote = document.querySelector("[data-vote-form]");
    if (vote && vote.querySelector("[name=vote_choice]:checked") && typeof vote.requestSubmit === "function") {
      event.preventDefault();
      vote.requestSubmit(vote.querySelector("[name=refresh_vote]"));
      return;
    }
    const cast = document.querySelector("[data-cast-form]");
    if (cast && cast.querySelector("[name=cast_choice]:checked") && typeof cast.requestSubmit === "function") {
      event.preventDefault();
      cast.requestSubmit(cast.querySelector("[name=refresh_cast]"));
      return;
    }
    if (dirty && !window.confirm("Checking for changes opens the latest page. Leave your unfinished form?")) {
      event.preventDefault();
    }
  });
  async function poll() {
    if (stopped) return;
    request = new AbortController();
    const timeout = window.setTimeout(() => request.abort(), 8000);
    try {
      const response = await fetch(root.dataset.statusUrl, {
        credentials: "same-origin", mode: "same-origin", cache: "no-store", redirect: "error",
        referrerPolicy: "no-referrer", signal: request.signal,
      });
      if (response.ok) {
        const state = await response.json();
        if (typeof state.mark === "string" && state.mark !== root.dataset.mark) {
          notice.hidden = false;
          return;
        }
      } else if (response.status === 404 || response.status === 403) {
        notice.hidden = false;
        return;
      }
    } catch { /* The manual check remains usable. */ }
    finally { window.clearTimeout(timeout); }
    if (!stopped) timer = window.setTimeout(poll, 10000);
  }
  timer = window.setTimeout(poll, 10000);
  window.addEventListener("pagehide", () => {
    stopped = true;
    window.clearTimeout(timer);
    request?.abort();
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) {
      stopped = false;
      window.clearTimeout(timer);
      poll();
    }
  });
})();
