"use strict";
// Presentation only. No storage, cookies, network calls or business decisions.
(() => {
  const row = document.querySelector(".domain-nav");
  let scrolling = false;
  let timer;
  const editing = () => document.activeElement && document.activeElement.matches("input,textarea,select,[contenteditable=true]");
  const update = () => {
    if (row) row.classList.toggle("collapsed", window.matchMedia("(max-width: 63.999rem)").matches && (editing() || scrolling));
  };
  document.addEventListener("focusin", update);
  document.addEventListener("focusout", () => setTimeout(update, 0));
  // Never hide a row while it owns focus: keyboard users must retain their place.
  document.addEventListener("scroll", () => {
    if (row && row.contains(document.activeElement)) return;
    scrolling = true; update(); clearTimeout(timer);
    timer = setTimeout(() => { scrolling = false; update(); }, 220);
  }, {passive:true, capture:true});
  window.addEventListener("resize", update);
})();

(() => {
  for (const form of document.querySelectorAll("form[data-list-size]")) {
    const select = form.querySelector("select");
    if (!select) continue;
    select.addEventListener("change", () => form.requestSubmit());
    const apply = form.querySelector("button");
    if (apply) apply.hidden = true;
    window.addEventListener("pageshow", () => {
      const rendered = select.querySelector("option[selected]");
      if (rendered) select.value = rendered.value;
    });
  }
})();

(() => {
  const entries = document.querySelectorAll("section.glossary-entry[id]");
  if (!entries.length) return;

  const focusEntry = () => {
    for (const entry of entries) {
      if (location.hash !== "#" + entry.id) continue;
      entry.scrollIntoView({block: "start"});
      entry.querySelector("h2").focus({preventScroll: true});
      break;
    }
  };
  window.addEventListener("pageshow", event => {
    if (!event.persisted) requestAnimationFrame(focusEntry);
  });
  window.addEventListener("hashchange", focusEntry);
  for (const link of document.querySelectorAll(".glossary-index a")) {
    link.addEventListener("click", event => {
      if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey &&
          link.hash === location.hash) requestAnimationFrame(focusEntry);
    });
  }
})();

(() => {
  const uses = document.querySelectorAll(".glossary-use");
  if (!uses.length) return;
  for (const use of uses) {
    const link = use.querySelector(".glossary-link");
    const tip = use.querySelector(".glossary-tip");
    let hovering = false;
    const position = () => {
      if (tip.hidden) return;
      const box = use.getBoundingClientRect();
      const room = document.documentElement.clientWidth - tip.offsetWidth - 8;
      tip.style.left = (Math.max(8, Math.min(box.left, room)) - box.left) + "px";
      let bottom = window.innerHeight;
      for (const bar of document.querySelectorAll(".main-nav, .domain-nav")) {
        const rect = bar.getBoundingClientRect();
        if (rect.top > box.top && rect.left < box.right && rect.right > box.left) {
          bottom = Math.min(bottom, rect.top);
        }
      }
      tip.classList.toggle("above", box.bottom + tip.offsetHeight > bottom &&
                           box.top >= tip.offsetHeight);
    };
    const show = () => {
      tip.hidden = false;
      position();
    };
    use.addEventListener("pointerenter", event => {
      if (event.pointerType === "touch") return;
      hovering = true;
      show();
    });
    use.addEventListener("pointerleave", () => {
      hovering = false;
      if (document.activeElement !== link) tip.hidden = true;
    });
    link.addEventListener("focus", show);
    link.addEventListener("blur", () => {
      if (!hovering) tip.hidden = true;
    });
    window.addEventListener("resize", position);
    window.addEventListener("scroll", position, {passive: true});
  }
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      for (const tip of document.querySelectorAll(".glossary-tip")) tip.hidden = true;
    }
  });
})();

(() => {
  // A suggestion only. Submission always sends the displayed answer.
  // A choice that changes the rest of its form: the button that asks for it is pressed for the person, and hidden.
  for (const button of document.querySelectorAll("button[data-with-choice]")) {
    const group = button.closest("fieldset, .field");
    if (!group) continue;
    button.hidden = true;
    group.addEventListener("change", event => {
      if (event.target.matches("input[type=radio], select")) button.click();
    });
  }
  for (const form of document.querySelectorAll("form[data-suggest-short-label]")) {
    const name = form.elements.namedItem("name");
    const label = form.elements.namedItem("short_label");
    let edited = Boolean(label.value);
    let suggested = "";
    label.addEventListener("input", () => { edited = true; });
    name.addEventListener("input", () => {
      if (edited || label.value !== suggested) return;
      const parts = name.value.normalize("NFC").match(/[\p{L}\p{N}]+(?:-[\p{L}\p{N}]+)*/gu) || [];
      if (/^(the|a|an)$/i.test(parts[0])) parts.shift();
      const first = Array.from(parts[0] || "").slice(0, 14).join("").replace(/-$/, "");
      suggested = /^(?:care)(?:-|$)|intevia/iu.test(first) ? "" : first;
      label.value = suggested;
    });
  }
})();

(() => {
  for (const form of document.querySelectorAll("form[data-circle-birth]")) {
    const submit = form.querySelector('button[type="submit"]');
    if (!submit) continue;
    const label = submit.textContent;
    form.addEventListener("submit", event => {
      if (event.defaultPrevented) return;
      if (submit.disabled) {
        event.preventDefault();
        return;
      }
      submit.disabled = true;
      submit.setAttribute("aria-busy", "true");
      submit.textContent = "… " + label;
    });
    window.addEventListener("pageshow", () => {
      submit.disabled = false;
      submit.removeAttribute("aria-busy");
      submit.textContent = label;
    });
  }
})();

(() => {
  for (const field of document.querySelectorAll("textarea[data-join-reason]")) {
    const counter = document.createElement("p");
    counter.className = "help";
    counter.setAttribute("role", "status");
    field.after(counter);
    const update = () => {
      const characters = Array.from(field.value);
      const space = /[\p{White_Space}\u001c-\u001f]/u;
      let start = 0;
      let end = characters.length;
      while (start < end && space.test(characters[start])) start++;
      while (end > start && space.test(characters[end - 1])) end--;
      const count = end - start;
      const limit = count >= 900 ? " (maximum 999)" : "";
      counter.textContent = count + " of at least 180 characters" + limit;
    };
    field.addEventListener("input", update);
    window.addEventListener("pageshow", update);
    update();
  }
})();

(() => {
  const input = document.querySelector("input[data-browser-zone]");
  if (input) {
    try {
      input.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    } catch {
      input.value = "";
    }
  }
})();

(() => {
  // A field that belongs to a choice before it: data-shown-when="every ends=times" shows it while "every" has an answer
  // and "ends" is "times". A hidden field is not sent. The form works without this script, with every field in sight.
  for (const form of document.querySelectorAll("form")) {
    const fields = form.querySelectorAll("[data-shown-when]");
    if (!fields.length) continue;
    const update = () => {
      for (const field of fields) {
        const shown = field.dataset.shownWhen.split(" ").every(part => {
          const [name, wanted] = part.split("=");
          const value = form.elements[name] ? form.elements[name].value : "";
          return wanted === undefined ? value !== "" : value === wanted;
        });
        field.disabled = !shown;
        field.closest(".field").hidden = !shown;
      }
    };
    form.addEventListener("change", update);
    window.addEventListener("pageshow", update);
    update();
  }
})();

(() => {
  const preview = document.querySelector("[data-demo-name]");
  const field = document.getElementById("conceive-name");
  if (!preview || !field) return;
  const show = () => { preview.textContent = (field.value.trim() || "Your organisation") + " [DEMO]"; };
  field.addEventListener("input", show);
  show();
})();
