// Private authoring dialogs. All editor changes go through the field's existing commands.
export function pickerDestination(form, pickerUrl) {
    const address = pickerUrl || form.getAttribute("action") || window.location.href;
    const url = new URL(address, document.baseURI);
    if (url.origin !== window.location.origin || !["https:", "http:"].includes(url.protocol) || url.username || url.password) {
        throw new Error("The link picker is unavailable.");
    }
    url.hash = "";
    return url;
}

export function editorDialogs({root, view, form, config, engine, commands, links, TextSelection, on, signal, flush, say, renderStatus, selectionState, notice}) {
    const el = name => root.querySelector("[data-" + name + "]");
    const dialog = el("dialog");
    const heading = root.querySelector('[data-command="heading"]');
    const panels = [...dialog.querySelectorAll("[data-panel]")];
    const status = el("dialog-status");
    const label = el("label");
    const address = el("address");
    const results = el("results");
    const headingButtons = [...dialog.querySelectorAll("[data-level]")];
    const tabs = [el("internal"), el("external")];
    const tabPanels = [el("records"), el("website")];
    const fieldId = root.querySelector("textarea").id;
    tabs.forEach((tab, i) => {
        const panel = tabPanels[i];
        tab.id = fieldId + "-link-tab-" + i;
        panel.id = fieldId + "-link-panel-" + i;
        tab.setAttribute("aria-controls", panel.id);
        panel.setAttribute("aria-labelledby", tab.id);
    });
    el("label-help").id = fieldId + "-link-label-help";
    let activePanel, headingChoice;
    let branch, page, receipt, selected, originalLink, confirmedAction, labelEdited;
    let invoker, pendingIntent, pending, serial = 0, targetDoc, targets, retry, lastMessage, lastCode;
    const click = (key, fn) => on(el(key), "click", fn);

    function report(message, code = null, failed = false) {
        lastMessage = message;
        lastCode = code;
        renderStatus(status, message, failed);
    }

    function refuse(message) {
        report(message, null, true);
    }

    function interrupt() {
        serial++;
        pending?.abort();
        pending = null;
        pendingIntent = null;
        results.removeAttribute("aria-busy");
    }

    function actionRow() {
        el("apply-heading").hidden = activePanel !== "heading";
        el("save-number").hidden = activePanel !== "number";
        el("insert").hidden = activePanel !== "link" || el("chooser").hidden || !!confirmedAction;
        el("confirm").hidden = !confirmedAction;
    }

    function clearConfirmation() {
        confirmedAction = null;
        el("confirmation").hidden = true;
        actionRow();
    }

    function open(panel, title) {
        activePanel = panel;
        interrupt();
        clearConfirmation();
        report("");
        invoker = document.activeElement;
        engine.rememberEditorSelection(view);
        dialog.setAttribute("aria-label", title);
        el("dialog-title").textContent = title;
        for (const p of panels) p.hidden = p.dataset.panel !== panel;
        if (!dialog.open) dialog.showModal();
    }

    function close(message, restore = false, failed = false) {
        interrupt();
        clearConfirmation();
        if (restore && !engine.restoreEditorSelection(view)) {
            message = "The text has changed. Select it again.";
            failed = true;
        }
        heading.setAttribute("aria-expanded", "false");
        dialog.close();
        if (restore && root.contains(invoker) && !dialog.contains(invoker)) invoker.focus();
        else view.focus();
        say(message, null, failed);
    }

    function cancel() { close("Cancelled.", true); }
    function restore() {
        if (engine.restoreEditorSelection(view)) return true;
        close("The text has changed. Select it again.", false, true);
        return false;
    }

    function offerConfirmation(message, action) {
        el("reason").textContent = message;
        confirmedAction = action;
        el("confirmation").hidden = false;
        actionRow();
        el("confirm").focus();
    }

    function run(command, message, confirm) {
        const field = root.querySelector("textarea");
        if (field.matches(":disabled") || field.readOnly || field.form !== form) {
            close("This field is no longer editable.", true, true);
            return;
        }
        if (!restore()) return;
        clearConfirmation();
        report("");
        if (command(view.state, view.dispatch, view)) {
            close(message);
            return;
        }
        engine.rememberEditorSelection(view);
        if (confirm && lastCode === engine.editorRefusalCodes.replaceFormatting) offerConfirmation(lastMessage, confirm);
        if (lastCode === engine.editorRefusalCodes.targetLimit) {
            refuse(config.limitMessage);
            el("replace-target").hidden = false;
            el("replace-target").focus();
        }
    }

    // A caret anywhere in a link edits its entire label, including at either edge.
    function linkAtSelection() {
        const {from, to} = view.state.selection;
        const at = view.state.doc.resolve(from);
        if (at.depth !== 1) return null;
        let found = null;
        at.parent.forEach((node, offset) => {
            const mark = node.marks.find(m => m.type === engine.editorSchema.marks.link);
            const start = at.start() + offset;
            if (!found && mark && from >= start && to <= start + node.nodeSize) {
                found = {label: node.textContent, ...mark.attrs};
            }
        });
        return found;
    }

    function refresh() {
        const {state} = view;
        const { $from, $to } = state.selection;
        el("edit-number").hidden = !$from.sameParent($to) || $from.parent.type.name !== "number_line";
    }

    function chooseHeading(level) {
        headingChoice = level;
        headingButtons.forEach((button, i) => {
            button.setAttribute("aria-checked", String(i === level));
            button.tabIndex = i === (level ?? 0) ? 0 : -1;
        });
        el("apply-heading").disabled = level === null;
    }

    function headingDialog() {
        open("heading", "Heading");
        const {blocks} = selectionState(view.state);
        const levels = new Set([...blocks].map(kind => {
            if (kind.startsWith("heading-")) return Number(kind.slice("heading-".length));
            return ["paragraph", "empty_line"].includes(kind) ? 0 : null;
        }));
        chooseHeading(levels.size === 1 ? [...levels][0] : null);
        heading.setAttribute("aria-expanded", "true");
        headingButtons[headingChoice ?? 0].focus();
    }

    headingButtons.forEach((button, level) => on(button, "click", () => chooseHeading(level)));
    click("apply-heading", () => {
        const level = headingChoice;
        if (level === null) return;
        run((state, dispatch) => {
            const {blocks} = selectionState(state);
            const alreadyApplied = level ? blocks.size === 1 && blocks.has("heading-" + level)
                : [...blocks].every(kind => kind === "paragraph" || kind === "empty_line");
            if (alreadyApplied) return true;
            return commands.block(level ? "heading" : "paragraph", level)(state, dispatch);
        }, "Heading updated.");
    });
    on(el("heading-options"), "keydown", event => {
        const index = headingButtons.indexOf(event.target);
        const count = headingButtons.length;
        const next = {ArrowDown: (index + 1) % count, ArrowUp: (index + count - 1) % count,
            ArrowRight: (index + 1) % count, ArrowLeft: (index + count - 1) % count, Home: 0, End: count - 1}[event.key];
        if (index < 0 || next === undefined) return;
        event.preventDefault();
        chooseHeading(next);
        headingButtons[next].focus();
    });
    click("edit-number", () => {
        if (!flush()) return;
        open("number", "Number");
        el("digits").value = view.state.selection.$from.parent.attrs.digits;
        el("digits").focus();
        el("digits").select();
    });
    click("save-number", () => run(commands.number(el("digits").value), "Number updated."));
    function style(key) {
        // Use the same conversion check for the button and its keyboard shortcut.
        say("");
        const changed = commands.style(key)(view.state, view.dispatch, view);
        const {message, code} = notice();
        if (changed) { view.focus(); say(key === "em" ? "Italic updated." : "Bold updated."); return; }
        if (code !== engine.editorRefusalCodes.replaceFormatting) { say(message, code, true); view.focus(); return; }
        open("confirm", "Replace formatting");
        offerConfirmation(message, () => run(commands.style(key, true), "Formatting replaced."));
    }

    async function request(fields, work, onRetry) {
        interrupt();
        const id = serial;
        pending = new AbortController();
        pendingIntent = fields.intent;
        results.setAttribute("aria-busy", "true");
        el("retry").hidden = true;
        retry = null;
        report(fields.intent === "page" || fields.intent === "search" ? "Loading documents…" : "Checking the link…");
        try {
            const csrf = form.elements.namedItem("csrfmiddlewaretoken")?.value;
            if (!csrf) throw new Error();
            const response = await fetch(pickerDestination(form, config.pickerUrl), {
                method: "POST", credentials: "same-origin", mode: "same-origin", redirect: "error",
                // A post names our own site, so that Django accepts it. Nothing is sent to another site.
                cache: "no-store", referrerPolicy: "same-origin", signal: pending.signal,
                headers: {Accept: "application/json"}, body: new URLSearchParams({...fields, csrfmiddlewaretoken: csrf}),
            });
            if (id !== serial) return;
            if (response.status === 404 || response.status === 403) {
                refuse(fields.intent === "website" ? "Document unavailable. For an INTEVIA address, choose the INTEVIA record from the list." :
                    "Document unavailable.");
                clearList();
                if (!labelEdited) label.value = "";
                receipt = null;
                return;
            }
            const data = await response.json();
            if (id !== serial) return;
            if (response.status === 400) {
                refuse(data.error || "Check the link details.");
                (fields.intent === "search" ? el("query") : label).focus();
                return;
            }
            if (!response.ok) throw new Error();
            work(data);
        } catch {
            if (id !== serial) return;
            refuse(onRetry ? "We couldn’t load the list. Try again." : "We couldn’t check the link. Try again.");
            retry = onRetry;
            el("retry").hidden = !retry;
        } finally {
            if (id === serial) { pending = null; pendingIntent = null; results.removeAttribute("aria-busy"); }
        }
    }

    function clearList() {
        page = null;
        selected = null;
        results.replaceChildren();
        el("pages").hidden = true;
        el("latest").hidden = true;
        el("glossary").hidden = true;
    }

    function showPage(data) {
        if (receipt && data.context !== receipt) {
            clearList();
            refuse("The authoring context has changed. Close the picker and open it again.");
            return false;
        }
        receipt = data.context;
        page = data;
        selected = null;
        const library = el("library");
        const value = library.value;
        library.replaceChildren(new Option("Choose a Library", ""));
        for (const item of data.libraries) library.add(new Option(item.name, item.value));
        library.value = [...library.options].some(option => option.value === value) ? value : "";
        results.replaceChildren();
        for (const row of data.rows) {
            const option = document.createElement("button");
            option.type = "button";
            option.setAttribute("role", "radio");
            option.setAttribute("aria-checked", "false");
            option.tabIndex = results.childElementCount ? -1 : 0;
            const title = document.createElement("strong");
            title.textContent = row.title;
            const detail = document.createElement("span");
            detail.textContent = [row.organisation, row.author_credit, row.published_date].filter(Boolean).join(" · ");
            option.append(title, detail);
            results.append(option);
        }
        el("latest").hidden = true;
        el("glossary").hidden = !data.glossary;
        el("glossary").setAttribute("aria-pressed", "false");
        el("pages").hidden = data.pages <= 1;
        el("page").textContent = "Page " + data.page + " of " + data.pages;
        el("prev").disabled = data.page <= 1;
        el("next").disabled = data.page >= data.pages;
        report(data.total ? data.total + (data.total === 1 ? " document found." : " documents found.") : "No documents found.");
        return true;
    }

    function search(number = null) {
        clearConfirmation();
        const previous = page;
        const fields = number !== null && previous ? {intent: "page", context: receipt,
            paging_state: previous.paging_state, page: String(number), size: String(previous.size)} :
            {intent: "search", search: el("query").value, library: el("library").value};
        clearList();
        const load = () => request(fields, showPage, load);
        return load();
    }

    function choose(row) {
        interrupt();
        clearConfirmation();
        selected = row;
        const index = page?.rows?.indexOf(row) ?? -1;
        Array.from(results.children).forEach((option, i) => {
            option.setAttribute("aria-checked", String(i === index));
            option.tabIndex = i === Math.max(index, 0) ? 0 : -1;
        });
        if (!labelEdited) label.value = row?.title || "";
        el("latest").hidden = !row || row === page?.glossary;
        el("glossary").setAttribute("aria-pressed", String(!!row && row === page?.glossary));
        report(row ? row.title : "Choose a Library document.");
    }

    function setBranch(value) {
        interrupt();
        clearConfirmation();
        branch = value;
        const website = branch === "website";
        tabs.forEach((tab, i) => {
            const active = branch === (i === 0 ? "internal" : "website");
            tab.setAttribute("aria-selected", String(active));
            tab.tabIndex = active ? 0 : -1;
            tabPanels[i].hidden = !active;
        });
        el("label-caption").textContent = website ? "Link text" : "Link text (optional)";
        el("label-help").hidden = website;
        if (website) label.removeAttribute("aria-describedby");
        else label.setAttribute("aria-describedby", el("label-help").id);
        actionRow();
        el("address-preview").hidden = true;
        el("targets").hidden = true;
        el("replace-target").hidden = true;
        if (!labelEdited) label.value = "";
        if (website) {
            report("");
            // A website insertion also needs a current authoring receipt.
            if (!receipt) request({intent: "search", search: ""}, data => { receipt = data.context; report(""); });
        } else {
            search();
        }
    }

    function editLink(initial = "internal") {
        if (!flush()) return;
        open("link", "Add a link");
        originalLink = linkAtSelection();
        const {from, to} = view.state.selection;
        label.value = originalLink?.label ?? view.state.doc.textBetween(from, to, "\n");
        labelEdited = !!label.value;
        address.value = originalLink?.kind === "website" ? originalLink.address : "";
        receipt = null;
        clearList();
        el("library").replaceChildren(new Option("Choose a Library", ""));
        el("query").value = "";
        el("targets").hidden = true;
        el("replace-target").hidden = true;
        el("existing").hidden = !originalLink;
        el("chooser").hidden = !!originalLink;
        actionRow();
        if (originalLink) {
            dialog.setAttribute("aria-label", "Edit link");
            el("dialog-title").textContent = "Edit link";
            el("current").textContent = originalLink.label;
            el("current-address").textContent = originalLink.kind === "website" ? originalLink.address : "";
            el("change").focus();
        } else {
            setBranch(initial);
            (initial === "website" ? address : el("query")).focus();
        }
    }

    function insert(checkOnly = false, confirmed = false) {
        const website = branch === "website";
        if (!website && !selected) { refuse("Choose a Library document or the Glossary."); (results.firstElementChild || el("query")).focus(); return; }
        if (website) {
            let url;
            try { url = new URL(address.value); } catch { /* The field keeps the entered address. */ }
            if ((address.value.startsWith("/") && !address.value.startsWith("//")) || url?.hostname === location.hostname) {
                refuse("Choose the INTEVIA record from the list."); address.focus(); return;
            }
            if (!url || url.protocol !== "https:" || url.username || url.password || address.value.length > 2048) {
                refuse("Use a web address starting with https://."); address.focus(); return;
            }
            if (!checkOnly && !label.value) { refuse("Enter link text."); label.focus(); return; }
        }
        if (!receipt) {
            request({intent: "search", search: ""}, data => { receipt = data.context; insert(checkOnly, confirmed); });
            return;
        }
        const fields = {intent: website ? "website" : "insert", context: receipt,
            address: website ? address.value : selected.address};
        if (labelEdited || website) fields.label = label.value || (checkOnly ? "Website" : "");
        if (!fields.label && !website) delete fields.label;
        request(fields, data => {
            if (website) {
                el("canonical").textContent = data.decision.address;
                el("address-preview").hidden = false;
            }
            if (checkOnly) { report("Address checked."); return; }
            if (originalLink && !sameSavedLink()) return;
            for (const [key, target] of engine.checkedLinkTargets([data.decision])) links.set(key, target);
            run(commands.link(data.decision.address, data.label, confirmed), originalLink ? "Link changed." : "Link inserted.",
                () => insert(false, true));
        });
    }

    // Restoring and immediately saving again uses the mapped range at the current revision.
    function sameSavedLink() {
        if (!restore()) return false;
        const current = linkAtSelection();
        if (!current || current.address !== originalLink.address || current.label !== originalLink.label) {
            close("The link has changed. Select it again.", false, true);
            return false;
        }
        engine.rememberEditorSelection(view);
        return true;
    }

    tabs.forEach((tab, i) => {
        const activate = index => setBranch(index === 0 ? "internal" : "website");
        on(tab, "click", () => { if (tab.getAttribute("aria-selected") !== "true") activate(i); });
        on(tab, "keydown", event => {
            const index = {ArrowRight: 1 - i, ArrowLeft: 1 - i, Home: 0, End: 1}[event.key];
            if (index === undefined) return;
            event.preventDefault();
            if (index !== i) activate(index);
            tabs[index].focus();
        });
    });
    click("change", () => {
        el("existing").hidden = true;
        el("chooser").hidden = false;
        setBranch(originalLink.kind === "website" ? "website" : "internal");
        (branch === "internal" ? el("query") : address).focus();
    });
    click("remove", () => {
        if (sameSavedLink()) run(commands.link(null), config.removedMessage);
    });
    click("search", () => search());
    click("prev", () => search(page.page - 1));
    click("next", () => search(page.page + 1));
    click("retry", () => retry?.());
    click("glossary", () => choose(page.glossary));
    on(results, "click", event => {
        const index = Array.from(results.children).indexOf(event.target.closest("button"));
        if (index >= 0) choose(page.rows[index]);
    });
    on(results, "keydown", event => {
        const index = Array.from(results.children).indexOf(event.target);
        const count = results.childElementCount;
        if (index < 0 || event.altKey || event.ctrlKey || event.metaKey) return;
        const next = {ArrowDown: (index + 1) % count, ArrowUp: (index + count - 1) % count,
            ArrowRight: (index + 1) % count, ArrowLeft: (index + count - 1) % count,
            Home: 0, End: count - 1}[event.key];
        if (!Number.isInteger(next)) return;
        event.preventDefault();
        choose(page.rows[next]);
        results.children[next].focus();
    });
    on(el("library"), "change", () => search());
    on(el("query"), "input", () => { interrupt(); clearList(); clearConfirmation(); report("Choose Search to update the list."); });
    for (const field of [label, address]) on(field, "input", () => {
        if (pendingIntent === "insert" || pendingIntent === "website") interrupt();
        clearConfirmation();
        if (field === label) labelEdited = true;
        el("address-preview").hidden = true;
        if (!pending) report("");
    });
    click("check", () => insert(true));
    click("insert", () => insert());
    click("confirm", () => confirmedAction?.());
    click("dismiss", cancel);
    click("replace-target", () => {
        targetDoc = view.state.doc;
        targets = [];
        let line = 0;
        targetDoc.descendants((node, pos) => {
            if (node.isBlock) line++;
            const mark = node.marks.find(m => m.type === engine.editorSchema.marks.link);
            if (mark && mark.attrs.kind !== "website") targets.push({pos, end: pos + node.nodeSize, words: node.textContent, line});
        });
        const list = el("target");
        list.replaceChildren(...targets.map((target, i) => new Option("Line " + target.line + " · " + target.words, String(i))));
        el("targets").hidden = false;
        list.focus();
    });
    click("use-target", () => {
        if (view.state.doc !== targetDoc) { refuse("The text has changed. Choose the link again."); return; }
        const target = targets[el("target").selectedIndex];
        if (!target || !restore()) return;
        close("");
        view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, target.pos, target.end)));
        editLink();
    });
    on(dialog, "cancel", event => { event.preventDefault(); cancel(); });
    on(dialog, "keydown", event => {
        if (event.key !== "Enter" || event.isComposing || event.target.tagName !== "INPUT") return;
        event.preventDefault();
        if (event.target === el("query")) search();
        else if (event.target === el("digits")) el("save-number").click();
        else insert();
    });
    signal.addEventListener("abort", () => {
        interrupt();
        if (dialog.open) dialog.close();
    }, {once: true});
    return {open: () => dialog.open, report, refresh, heading: headingDialog, link: editLink, style};
}
