"use strict";
const invitation = document.querySelector("[data-invitation]");
if (invitation && location.hash.length > 1) {
    invitation.elements.key.value = location.hash.slice(1);
    history.replaceState(null, "", location.pathname);
    invitation.submit();
}
for (const button of document.querySelectorAll("[data-copy-guest]")) {
    button.addEventListener("click", async () => {
        const message = button.form.querySelector("[role=status]");
        try {
            await navigator.clipboard.writeText(button.dataset.copyGuest);
            message.textContent = "Invitation link copied.";
        } catch {
            const field = button.form.querySelector("input[readonly]");
            field.hidden = false;
            field.select();
            message.textContent = "Copy the selected link.";
        }
    });
}
for (const line of document.querySelectorAll("[data-start]")) {
    const start = new Date(line.dataset.start);
    const end = new Date(+start + Number(line.dataset.minutes) * 60000);
    const day = new Intl.DateTimeFormat("en-GB", {dateStyle:"full"});
    const time = new Intl.DateTimeFormat("en-GB", {timeStyle:"short"});
    const finish = day.format(start) === day.format(end) ? "" : day.format(end) + ", ";
    line.textContent = day.format(start) + ", " + time.format(start) + " to " + finish + time.format(end) + " your time";
}
