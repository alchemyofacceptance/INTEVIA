"use strict";
// Copy one address shown on the page (ruling XH2). Without a clipboard the button never shows.
(() => {
  for (const row of document.querySelectorAll(".address-copy")) {
    const source = row.querySelector(".address-copy-text");
    const button = row.querySelector(".address-copy-button");
    const said = row.querySelector(".address-copy-said");
    const byHand = row.parentElement.querySelector(".address-copy-by-hand");
    if (!source || !button || !said) continue;
    let timer;
    const reset = () => { clearTimeout(timer); button.classList.remove("copied"); said.textContent = ""; };
    window.addEventListener("pagehide", reset);
    button.addEventListener("click", async () => {
      reset();
      try {
        await navigator.clipboard.writeText(source.textContent.trim());
        if (byHand) byHand.hidden = true;
        button.classList.add("copied");
        said.textContent = "Copied";
        timer = setTimeout(reset, 4000);
      } catch {
        // A refused clipboard leaves the address selected, and the page says to copy it by hand.
        window.getSelection()?.selectAllChildren(source);
        if (byHand) byHand.hidden = false;
      }
    });
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") button.hidden = false;
  }
})();
