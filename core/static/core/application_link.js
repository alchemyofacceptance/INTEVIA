(() => {
  const form = document.getElementById("application-link");
  if (!window.fetch || !window.FormData) return;
  const result = document.getElementById("link-result");
  const copy = form.querySelector('button[type="submit"]');
  const share = document.getElementById("share-apply");
  function show(kind, text) {
    result.className = "notice " + kind;
    result.setAttribute("role", kind === "refusal" ? "alert" : "status");
    result.textContent = text;
    if (kind === "refusal") {
      const row = document.createElement("p");
      row.className = "next-action link-row";
      const link = document.createElement("a");
      link.className = "button secondary";
      link.href = form.dataset.review;
      link.textContent = "Review latest settings";
      row.append(link);
      result.append(row);
    }
  }
  async function perform(sharing) {
    copy.disabled = share.disabled = true;
    result.replaceChildren();
    result.className = "";
    try {
      const response = await fetch(form.action, {
        method: "POST", body: new FormData(form), headers: {Accept: "application/json"},
        mode: "same-origin", cache: "no-store", redirect: "error"
      });
      if (!response.headers.get("content-type")?.includes("application/json")) {
        window.location.assign(form.dataset.review);
        return;
      }
      const data = await response.json();
      if (!response.ok || !data.link) {
        show("refusal", data.message || "We could not check the Apply link. No link was copied. Check the latest settings.");
        return;
      }
      if (sharing) {
        await navigator.share({url: data.link});
        return;
      }
      await navigator.clipboard.writeText(data.link);
      show("success", data.message || "Apply link copied.");
    } catch (error) {
      if (sharing && error.name === "AbortError") return;
      console.warn("Apply link could not be retrieved, copied or shared.", error.name);
      copy.textContent = "Try copying again";
      share.hidden = typeof navigator.share !== "function";
      show("refusal", "We could not confirm the Apply link was copied. The browser could not complete the request. Your settings have not changed. Try copying again. If this continues, ask another Organisation Coordinator for help.");
    } finally {
      copy.disabled = share.disabled = false;
    }
  }
  form.addEventListener("submit", event => { event.preventDefault(); perform(false); });
  share.addEventListener("click", () => perform(true));
})();
