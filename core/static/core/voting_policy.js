// While a choice is being made, show what INTEVIA says of it before anything is saved. The page works without this: the same
// words stand on it after "Save and continue", and on the check.
(() => {
  const form = document.getElementById("policy-step");
  if (!form) return;
  let turn = 0, wait;
  const look = async () => {
    const mine = ++turn, asked = new URLSearchParams({look: "1"});
    for (const [name, value] of new FormData(form)) if (!["csrfmiddlewaretoken", "seen"].includes(name)) asked.append(name, value);
    try {
      const answer = await fetch(form.dataset.look + "?" + asked, {credentials: "same-origin", headers: {"X-Requested-With": "fetch"}});
      if (!answer.ok || mine !== turn) return;
      const page = new DOMParser().parseFromString(await answer.text(), "text/html");
      for (const place of form.querySelectorAll("[data-beside]")) {
        const found = page.getElementById(place.id);
        if (found) { place.replaceChildren(...found.childNodes); place.hidden = found.hidden; }
      }
      for (const card of form.querySelectorAll("section[id], [data-percent]")) {
        const found = page.getElementById(card.id);
        if (found) card.hidden = found.hidden;
      }
    } catch { /* The words that stand stay, and the choice is judged when it is saved. */ }
  };
  form.addEventListener("input", () => { clearTimeout(wait); wait = setTimeout(look, 250); });
  window.addEventListener("pageshow", event => { if (event.persisted) look(); });
})();
