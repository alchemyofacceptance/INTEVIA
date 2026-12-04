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
