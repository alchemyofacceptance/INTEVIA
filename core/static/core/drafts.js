// Only opaque sign-out generations cross tabs. All draft data lives in this tab.
(() => {
  "use strict";
  const shell = document.getElementById("intevia-maintenance");
  const {scope, member, logout, post} = shell.dataset;
  const storage = "intevia.tab.words.1", signout = "intevia.signout.1", lifetime = 86400000;
  // A successful original GET already admitted its form. A missing revision
  // can never justify writing an old draft back into a current field.
  let initial = {};
  try { initial = JSON.parse(shell.dataset.draftBaseline || "{}") || {}; }
  catch { /* Ordinary writing still works without a usable baseline. */ }
  const region = document.createElement("p");
  region.className = "notice"; region.hidden = true; region.setAttribute("role", "status");
  const main = document.getElementById("main-content");
  if (main) main.prepend(region);
  else shell.after(region);
  const tell = message => { region.textContent = message; region.hidden = !message; };
  const id = () => crypto.randomUUID().replaceAll("-", "");
  const fields = new Map();
  const notice = "Your words are kept in this tab for up to 24 hours. On a shared computer, save or discard them before you leave.";
  const unavailable = "Local draft recovery is unavailable. Copy your words before you leave this page.";
  const uncertain = "We could not confirm your save. Check the saved version before trying again.";
  const login = "Sign in again in this tab to recover your work.";
  const mismatch = "INTEVIA could not match this form to the words kept in this tab. What is on this page stays as it is.";
  const denied = "Your access to this form was refused. Words kept for it cannot be put back here.";
  const offline = "INTEVIA could not be reached.";
  const late = "INTEVIA took too long to answer.";
  const maintenance = "INTEVIA is being updated.";
  // These three pass by themselves. Between the reason and what comes next stands where the words are now.
  const passing = new Map([[maintenance, "You can go on in a few minutes."],
    [offline, "INTEVIA tries again by itself."], [late, "INTEVIA tries again by itself."]]);
  let generation, enabled = true, checking = 0, interrupted = false;
  let timer, dead = false, pending = null;

  // Only generated offers and selectable recovery copies belong to this guard.
  // Never hide, replace, disable or delay the server's original form.
  function withdraw(message = "") {
    for (const group of fields.values()) group.area.replaceChildren();
    if (message) tell(whole(message) + (fields.size && !enabled ? " " + unavailable : ""));
  }
  function whole(message) {
    if (!passing.has(message)) return message;
    const here = document.querySelector("[data-draft-preview]") ||
      [...fields.values()].some(group => values(group).some(word => word.value.trim()));
    let kept = false;
    try { kept = rows().some(r => r.member === member && r.generation === generation && r.until > Date.now()); }
    catch { /* Without storage no words are kept. */ }
    return [message, here ? "Your words are still on this page." : kept ? "Your words are kept in this tab." : "",
      passing.get(message)].filter(Boolean).join(" ");
  }
  try { window.opener = null; } catch { /* Browser enforces isolation. */ }

  function rows() {
    if (!enabled) return [];
    const all = JSON.parse(sessionStorage.getItem(storage) || "[]");
    if (!Array.isArray(all)) throw Error();
    return all;
  }
  function showNotices(all) {
    for (const group of fields.values()) {
      group.notice.hidden = dead || !enabled || !all.some(row => matches(row, group));
    }
  }
  function write(all) {
    if (!enabled) return;
    if (all.length) sessionStorage.setItem(storage, JSON.stringify(all));
    else sessionStorage.removeItem(storage);
    showNotices(all);
    clearTimeout(timer);
    if (all.length) timer = setTimeout(sweep, Math.max(1, Math.min(...all.map(r => r.until)) - Date.now()));
  }
  function failStorage() {
    try { sessionStorage.removeItem(storage); } catch { /* Access denied. */ }
    enabled = false;
    showNotices([]);
    withdraw();
    tell(unavailable);
  }
  function fill(input, value) {
    const editor = input.closest("[data-text-editor]");
    if (editor) {
      editor.dispatchEvent(new CustomEvent("intevia:restore", {detail:value}));
      if (!editor.querySelector("[data-visual]").hidden) return;
    }
    input.value = value;
  }
  function clearWorkingCopy(group) {
    group.area.replaceChildren();
    group.restoring = true;
    try {
      for (const input of group.inputs) {
        const editor = input.closest("[data-text-editor]");
        editor?.querySelector("dialog[open]")?.close();
        const words = editor?.querySelector("[data-words]");
        if (words) words.textContent = "";
        fill(input, "");
      }
      group.active = null;
      group.changed = false;
      group.last = JSON.stringify(values(group));
    } finally { group.restoring = false; }
  }
  function endSession() {
    // Used only for deliberate exit, an invalidated generation or a positively
    // different member. Transport errors and refused probes do not come here.
    dead = true; ++checking;
    showNotices([]);
    withdraw(login);
    for (const group of fields.values()) clearWorkingCopy(group);
    document.querySelectorAll("[data-draft-preview]").forEach(node => node.replaceChildren());
  }
  function sweep() {
    if (dead || !enabled) return;
    try {
      const marker = localStorage.getItem(signout);
      if (marker !== generation) {
        // A resumed old document must never sweep a newer member’s entries.
        write(rows().filter(r => marker && r.generation === marker));
        endSession();
        return;
      }
      const all = rows(), keep = all.filter(r => marker && r.generation === marker &&
        r.until > Date.now() && r.edited <= Date.now());
      write(keep);

      for (const group of fields.values()) {
        if (group.active && !keep.some(r => r.id === group.active)) {
          group.active = null; // Detach the stored copy. The next edit starts from the live fields.
          tell("The saved copy has expired. Nothing on this page has changed.");
        }
        for (const entry of group.area.querySelectorAll("[data-copy]")) {
          if (!keep.some(r => r.id === entry.dataset.copy)) entry.remove();
        }
      }
    } catch {
      try { sessionStorage.removeItem(storage); } catch { /* No access. */ }
      failStorage();
    }
  }
  function explicitExit() {
    try { sessionStorage.removeItem(storage); } catch { failStorage(); }
    try { localStorage.setItem(signout, Date.now() + "." + id()); }
    catch { failStorage(); }
    // Do not remove the logout form or interfere with its native submission.
    endSession();
  }
  try {
    generation = localStorage.getItem(signout);
    if (!generation) {
      sessionStorage.removeItem(storage);
      generation = "initial";
      localStorage.setItem(signout, generation);
    }
    sweep();
  } catch {
    try { sessionStorage.removeItem(storage); } catch { /* Browser denied storage. */ }
    failStorage();
  }

  function values(group) {
    return group.inputs.map(input => {
      const editor = input.closest("[data-text-editor]");
      const recovery = editor?.querySelector("[data-recovery]:not([hidden]) [data-words]");
      const format = editor ? "source" : "plain";
      return {name:input.name, format:recovery ? "words" : format,
              value:recovery ? recovery.textContent : input.value};
    });
  }
  function checkpoint(group, edit = false) {
    if (!enabled || dead || !group || group.restoring) return;
    sweep();
    if (!enabled || dead) return;
    try {
      const words = values(group);
      const snapshot = JSON.stringify(words);
      if (snapshot === group.last) return;
      if (!edit && !group.changed) return;
      const all = rows();
      let row = all.find(r => r.id === group.active);
      if (!row) {
        row = {id:id(), scope, member, generation, key:group.key, revision:group.revision, seq:0};
        all.push(row);
      }
      row.words = words; row.seq++;
      // A button for an older sequence must not discard a later edit.
      for (const entry of group.area.querySelectorAll("[data-copy]")) {
        if (entry.dataset.copy === row.id) entry.remove();
      }
      row.edited = Date.now(); row.until = row.edited + lifetime;
      delete row.sent;
      for (const item of all) if (item.key === row.key && item.scope === scope) item.pending = false;
      row.pending = true;
      write(all);
      group.changed = true; group.active = row.id; group.last = snapshot;
    } catch { failStorage(); }
  }
  function flush() {
    if (!dead) {
      document.querySelectorAll("[data-text-editor]").forEach(editor =>
        editor.dispatchEvent(new Event("intevia:flush")));
      for (const group of fields.values()) checkpoint(group);
    }
  }
  function button(label, fn) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "button secondary"; b.textContent = label;
    b.addEventListener("click", fn);
    return b;
  }
  function matches(row, group) {
    return row.scope === scope && row.key === group.key && row.member === member &&
      row.generation === generation && row.until > Date.now();
  }
  function offer(group, admitted) {
    const box = group.area;
    const list = rows().filter(r => matches(r, group) && admitted.has(r.id) && admitted.get(r.id) === r.seq);
    // Preserve a selection in a copy-only field during unchanged timer checks.
    const existing = [...box.children];
    if (list.length === existing.length &&
        list.every((r, i) => existing[i].dataset.copy === r.id && existing[i].dataset.seq === String(r.seq))) return;
    box.replaceChildren();
    // Display only candidates which were in this specific successful check.
    list.forEach((row, index) => {
      const line = document.createElement("div");
      line.dataset.copy = row.id;
      line.dataset.seq = String(row.seq);
      const title = document.createElement("p");
      title.textContent = "Draft " + (index + 1) + " · " + new Intl.DateTimeFormat("en-GB", {
        day:"numeric", month:"long", year:"numeric", hour:"2-digit", minute:"2-digit",
        hourCycle:"h23", timeZone:"UTC", timeZoneName:"short"
      }).format(new Date(row.edited)).replace(" at ", ", ") +
        (row.pending ? " · last edited here" : "") + (row.sent ? " · " + uncertain : "");
      line.append(title, button("Restore", async () => {
        const current = await validateRow(row);
        if (!current || dead || !line.isConnected) return;
        // Treat a change made during the check as newer work even if the
        // browser or a field extension did not send an input event.
        if (group.last !== JSON.stringify(values(group))) checkpoint(group, true);
        if (dead || !enabled || !line.isConnected) return;
        if ((group.changed && group.active !== row.id) || group.revision !== current || row.revision !== current ||
            group.form.querySelector("dialog[open]") || row.words.some(w => w.format === "words")) {
          const words = document.createElement("textarea");
          words.readOnly = true; words.rows = 8;
          words.setAttribute("aria-label", "Recovered words for copying");
          words.value = row.words.map(w => w.name + "\n" + w.value).join("\n\n");
          line.append("The saved version or editor has changed. Copy the words you want into the current form and save it there.", words);
          words.focus();
          return;
        }
        if (group.active === row.id && group.changed) {
          title.textContent = "This draft is already in the form.";
          return;
        }
        // The only mask spans synchronous assignment after successful
        // authorisation. No network, timer or user decision runs under it.
        group.restoring = true;
        const regions = group.inputs.map(el => el.closest("[data-text-editor]") || el);
        try {
          for (const node of regions) node.setAttribute("data-draft-restoring", "");
          for (const input of group.inputs) {
            const word = row.words.find(w => w.name === input.name);
            if (word) fill(input, word.value);
          }
          group.active = row.id; group.last = JSON.stringify(values(group));
          group.changed = true;
          title.textContent = "Restored in this form. Nothing has been submitted.";
        } finally {
          for (const node of regions) node.removeAttribute("data-draft-restoring");
          group.restoring = false;
        }
      }), button("Discard", () => {
        sweep();
        if (!enabled || dead || !line.isConnected || !confirm("Discard this local copy?")) return;
        try {
          write(rows().filter(r => r.id !== row.id || r.seq !== row.seq));
          if (group.active === row.id) clearWorkingCopy(group);
          line.remove();
        } catch { failStorage(); }
      }));
      box.append(line);
    });
  }
  async function check(address = "", sent = "") {
    const epoch = checking;
    const timeout = new AbortController();
    const t = setTimeout(() => timeout.abort(), 10000);
    try {
      const headers = {};
      if (address) headers["X-Draft-Scope"] = address;
      if (sent) headers["X-Draft-Submission"] = sent;
      const answer = await fetch("/_draft-scope", {mode:"same-origin", credentials:"same-origin",
        cache:"no-store", redirect:"error", referrerPolicy:"no-referrer", headers, signal:timeout.signal});
      if (answer.status === 401) throw Error(login);
      if (answer.status === 403 || answer.status === 404) throw Error(denied);
      if (answer.status === 503) throw Error(maintenance);
      if (!answer.ok) throw Error(offline);
      const result = await answer.json();
      if (epoch !== checking || dead) throw Error();
      if (typeof result?.member !== "string" || !/^[a-f0-9]{64}$/.test(result.member)) throw Error(mismatch);
      if (result.member !== member) {
        if (enabled) write(rows().filter(r => r.member !== member));
        endSession(); throw Error(login);
      }
      return result;
    } catch (error) {
      if (timeout.signal.aborted) throw Error(late);
      // Never reflect a request, arbitrary response or exception string in the page.
      if ([login, denied, maintenance, mismatch].includes(error?.message)) throw error;
      throw Error(offline);
    } finally { clearTimeout(t); }
  }
  function version(result, key) {
    const names = JSON.parse(key);
    const fingerprints = names.map(n => result.fields?.[n]);
    if (!fingerprints.length || !fingerprints.every(value =>
      typeof value === "string" && /^[a-f0-9]{64}$/.test(value))) return null;
    return JSON.stringify(fingerprints);
  }
  function forget(row, revoked) {
    const all = rows();
    if (!all.some(r => r.id === row.id && r.seq === row.seq)) return;
    write(all.filter(r => r.id !== row.id));
    for (const group of fields.values()) {
      if (group.active !== row.id) continue;
      if (revoked) clearWorkingCopy(group);
      else { group.active = null; group.changed = false; }
    }
  }
  function failCheck(error) {
    const message = [login, denied, maintenance, mismatch, late].includes(error?.message)
      ? error.message : offline;
    withdraw(message);
  }
  async function validateRow(row) {
    const epoch = checking;
    try {
      const result = await check(row.scope);
      sweep();
      if (epoch !== checking || !enabled || dead ||
          !rows().some(r => r.id === row.id && r.seq === row.seq)) return null;
      if (result.denied === true) {
        forget(row, true);
        withdraw(denied);
        return null;
      }
      const rev = version(result, row.key);
      if (!rev) withdraw(mismatch);
      return rev;
    } catch (error) {
      if (epoch === checking && !dead) failCheck(error);
      return null;
    }
  }
  async function refresh(first = false) {
    if (dead || !enabled) return;
    const epoch = ++checking;
    sweep();
    if (dead || !enabled) return;
    const admitted = new Map();
    const decisions = new Map();
    let problem = "";
    try {
      let copies = rows();
      if (copies.some(r => r.member !== member)) {
        // A resumed history entry could itself belong to an earlier member.
        await check();
        if (dead || epoch !== checking) return;
        copies = rows().filter(r => r.member === member);
        write(copies);
      }
      if (first && scope && post !== "yes" && Object.keys(initial).length) {
        decisions.set(scope, {member, fields:initial});
      }
      for (const row of copies) {
        if (epoch !== checking || dead) return;
        try {
          // A receipt read needs no view. Never grant a receipt to a different
          // nonce, even when two drafts share the same permission decision.
          if (row.sent?.nonce && row.sent.seq === row.seq) {
            const receipt = await check("", row.sent.nonce);
            if (epoch !== checking || dead) return;
            if (receipt.confirmed === true) { forget(row, false); continue; }
          }
          if (!decisions.has(row.scope)) {
            decisions.set(row.scope, check(row.scope));
          }
          const result = await decisions.get(row.scope);
          if (epoch !== checking || dead) return;
          if (result.denied === true) {
            forget(row, true);
            if (row.scope === scope) problem = denied;
          } else if (version(result, row.key)) {
            admitted.set(row.id, row.seq);
          } else if (row.scope === scope) problem = mismatch;
        } catch (error) {
          if (epoch !== checking || dead) return;
          if (error.message === login || error.message === maintenance) throw error;
          if (row.scope === scope) problem = error.message;
        }
      }
      sweep();
      if (epoch !== checking || dead || !enabled) return;
      if (problem) { failCheck(Error(problem)); return; }
      for (const group of fields.values()) offer(group, admitted);
      // While INTEVIA is closed, or the session has lapsed, the notice stays. It goes when the site answers again.
      if (!interrupted) tell("");
    } catch (error) {
      if (epoch === checking && !dead) failCheck(error);
    }
  }

  // A submit button named "action" shadows the JavaScript form.action
  // property. Study Note and Library forms both use that button name.
  function destination(form) {
    try { return new URL(form.getAttribute("action") || location.href, document.baseURI); }
    catch { return null; }
  }
  function bind() {
    if (dead) return;
    if (scope) for (const form of document.forms) {
      if (form.getAttribute("method")?.toLowerCase() !== "post" ||
          destination(form)?.origin !== location.origin) continue;
      const inputs = [...form.elements].filter(el => el.name && !el.disabled && !el.readOnly &&
        (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && ["text", "url"].includes(el.type))));
      if (!inputs.length) continue;
      const prefix = form.getAttribute("id") === "clarity-input" ? "clarity." : "";
      const key = JSON.stringify(inputs.map(el => prefix + el.name).sort());
      const area = document.createElement("div");
      area.className = "field-stack"; area.dataset.draftRecovery = "";
      const warning = document.createElement("p");
      warning.className = "notice form-width";
      warning.dataset.draftNotice = "";
      warning.hidden = true;
      warning.setAttribute("role", "status");
      warning.textContent = notice;
      form.before(area, warning);
      const group = {area, notice:warning, inputs, key, form, revision:version({fields:initial}, key)};
      group.last = JSON.stringify(values(group));
      for (const input of inputs) input.autocomplete = "off";
      fields.set(form, group);
      if (enabled && post === "yes") {
        // Preserve the original revision through validation or a return from
        // Preview only for the exact instance whose words came back.
        try {
          const pendingRows = rows().filter(r => matches(r, group) && r.pending);
          if (pendingRows.length === 1 && JSON.stringify(pendingRows[0].words) === group.last) {
            group.active = pendingRows[0].id;
            group.revision = pendingRows[0].revision;
            group.changed = true;
          }
        } catch { failStorage(); }
      }
      const save = e => {
        if (inputs.includes(e.target) || e.target.closest("[data-surface]")) checkpoint(group, true);
      };
      for (const event of ["input", "compositionend", "intevia:edit"]) form.addEventListener(event, save);
      // A deferred download can finish after someone has already typed.
      if (inputs.some(el => el.value !== el.defaultValue)) {
        group.last = null;
        checkpoint(group, true);
      }
    }
    if (fields.size && !enabled) tell(unavailable);
    if (enabled) {
      try { showNotices(rows()); }
      catch { failStorage(); }
    }
    refresh(true);
    setInterval(() => { if (!document.hidden && !dead && enabled) refresh(); }, 60000);
  }
  // Recovery is optional. Keep the original gesture, submitter, CSRF, widget
  // validation and command's authoritative access/revision check on every Save.
  // No recovery fetch, cancellation, synthetic submit or retry on this path.
  document.addEventListener("submit", event => {
    const form = event.target;
    const target = destination(form);
    if (!target || target.origin !== location.origin) return;
    if (target.pathname === logout) { explicitExit(); return; }
    if (dead || !scope || (!fields.has(form) && !form.closest("[data-draft-preview]"))) return;
    flush();
    pending = form;
    setTimeout(() => { pending = null; }, 0);
  }, true);
  // Runs after the widget's own formdata encoding. Preserve the submitter and CSRF.
  document.addEventListener("formdata", event => {
    if (!enabled || dead || pending !== event.target) return;
    pending = null;
    const data = event.formData, group = fields.get(event.target);
    try {
      if (group) checkpoint(group);
      const all = rows();
      const selected = all.filter(r => r.scope === scope && (group ? r.id === group.active :
        r.pending && data.get("action") === "save" && data.get("content__encoding") === "json-string"));
      if (selected.length !== 1) return;
      const row = selected[0];
      const exact = row.words.every(word => {
        if (word.format === "words" || data.getAll(word.name).length !== 1) return false;
        const raw = data.get(word.name);
        const wire = data.get(word.name + "__encoding") === "json-string" ? JSON.parse(raw) : raw;
        return typeof wire === "string" && wire.replace(/\r\n?/g,"\n") === word.value.replace(/\r\n?/g,"\n");
      });
      if (!exact) return;
      if (["preview", "edit", "add"].includes(data.get("action")) ||
          (data.has("do") && !["save", "confirm"].includes(data.get("do")))) return;
      row.sent = {nonce:id(), seq:row.seq};
      write(all);
      data.append("_intevia_draft_submission", row.sent.nonce);
    } catch { failStorage(); }
  });
  function suspend() {
    if (dead) return;
    flush();
    ++checking;
    withdraw();
  }
  function leavePage() {
    suspend();
    // Do not put a checkpointed local copy into the history cache. Leave the
    // controls in place. A return offers Restore after fresh authorisation.
    if (!enabled || dead) return;
    for (const group of fields.values()) {
      if (group.active && group.changed) clearWorkingCopy(group);
    }
  }
  function recheck() {
    if (dead || document.hidden) return;
    withdraw();
    if (!enabled && !interrupted) tell(fields.size ? unavailable : "");
    refresh();
  }
  window.addEventListener("pagehide", leavePage);
  document.addEventListener("freeze", suspend);
  document.addEventListener("resume", recheck);
  window.addEventListener("pageshow", e => { if (e.persisted) recheck(); });
  window.addEventListener("online", recheck);
  window.addEventListener("offline", () => {
    suspend();
    if (fields.size) withdraw(offline);
  });
  window.addEventListener("focus", recheck);
  window.addEventListener("storage", e => {
    if (e.key === signout || !e.key) {
      if (enabled) sweep();
      else if (e.key === signout && e.newValue !== generation) endSession();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) suspend(); else recheck();
  });
  document.addEventListener("intevia:available", () => {
    if (interrupted) { interrupted = false; recheck(); }
  });
  document.addEventListener("intevia:unavailable", event => {
    if (dead) return;
    interrupted = true;
    // A status poll is distinct from an optional recovery probe. On an
    // actual session lapse put checkpointed words away until sign-in.
    if (event.detail === 401) leavePage(); else suspend();
    if (fields.size || document.querySelector("[data-draft-preview]")) {
      withdraw(event.detail === 503 ? maintenance : login);
    }
  });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind, {once:true});
  else bind();
})();
