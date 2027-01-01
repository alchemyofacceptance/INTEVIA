// The native form exposes every field. Enhance the disclosure when scripting is available.
for (const form of document.querySelectorAll("form[data-library-add]")) {
    const own = form.elements.namedItem("own_work");
    const group = form.querySelector("[data-shared-work]");
    const mine = form.querySelector("[data-own-work]");
    const credit = form.elements.namedItem("author_credit");
    const nativeHelp = group.querySelector("[data-native-credit-help]");
    nativeHelp.hidden = true;
    const descriptions = (credit.getAttribute("aria-describedby") || "").split(/\s+/)
        .filter(id => id && id !== nativeHelp.id);
    if (descriptions.length) credit.setAttribute("aria-describedby", descriptions.join(" "));
    else credit.removeAttribute("aria-describedby");
    function update() {
        group.hidden = own.checked;
        if (mine) mine.hidden = !own.checked;
        for (const input of group.querySelectorAll("input")) {
            input.setAttribute("aria-required", String(!own.checked));
        }
    }
    own.addEventListener("change", update);
    form.addEventListener("reset", () => requestAnimationFrame(update));
    window.addEventListener("pageshow", update);
    update();
}
