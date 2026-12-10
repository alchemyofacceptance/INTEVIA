(() => {
  const reason = document.getElementById("r");
  const count = document.getElementById("reason-count");
  const format = new Intl.NumberFormat("en-GB");
  const update = () => {
    const text = reason.value.replace(/\r\n?/g, "\n").normalize("NFC")
      .replace(/^[\p{White_Space}\u001c-\u001f]+|[\p{White_Space}\u001c-\u001f]+$/gu, "");
    const length = Array.from(text).length;
    const total = length < 180 ? "at least 180" : format.format(Number(reason.dataset.limit));
    count.textContent = format.format(length) + " of " + total + " characters";
  };
  reason.addEventListener("input", update);
  window.addEventListener("pageshow", update);
  update();
})();
