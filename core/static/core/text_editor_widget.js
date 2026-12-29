// The platform field owns its view, checks, selection and history per instance.
// The vendored ProseMirror modules carry their MIT notices beside the modules.
const views = new WeakMap();
const plainSources = new WeakMap();
const vendor = "./vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/";
const fallbackMessage = "The formatting controls couldn’t load. You can still write in the plain text field.";
const normalise = text => text.replace(/\r\n?/g, "\n");

function sendSource(data, name, source) {
    // Form encoders normalise newlines. Quote the one named value for transport.
    data.set(name, JSON.stringify(source));
    data.set(name + "__encoding", "json-string");
}

function refuseTransfer(data, field, words) {
    data.set(field.name, words);
    data.set(field.name + "__encoding", "not-ready");
}

function keepPlainSource(field, source) {
    plainSources.get(field)?.controller.abort();
    const controller = new AbortController();
    plainSources.set(field, {source, controller});
    const form = field.form;
    const clear = () => { controller.abort(); plainSources.delete(field); };
    form.addEventListener("formdata", event => {
        if (field.form !== form) { clear(); return; }
        if (event.formData.has(field.name) && !field.matches(":disabled") && normalise(source) === field.value) {
            sendSource(event.formData, field.name, source);
        }
    }, {signal: controller.signal});
    form.addEventListener("reset", event => setTimeout(() => {
        if (!event.defaultPrevented) clear();
    }, 0), {signal: controller.signal});
}

function selectionState(state) {
    const {from, to, empty, $from, $to} = state.selection;
    const blocks = new Set();
    const marks = new Set();
    const first = Math.min($from.index(0), state.doc.childCount - 1);
    let last = Math.min($to.index(0), state.doc.childCount - 1);
    if (!empty && $to.depth && !$to.parentOffset && last > first) last--;
    for (let i = first; i <= last; i++) {
        const line = state.doc.child(i);
        blocks.add(line.type.name === "heading" ? "heading-" + line.attrs.level : line.type.name);
    }
    if (empty) {
        marks.add((state.storedMarks || $from.marks())[0]?.type.name || "");
    } else {
        state.doc.nodesBetween(from, to, node => {
            if (node.isText) marks.add(node.marks[0]?.type.name || "");
        });
    }
    return {blocks, marks};
}

function pressed(kinds, kind) {
    if (!kinds.has(kind)) return "false";
    return kinds.size === 1 ? "true" : "mixed";
}

export function unmountTextEditor(root) {
    return views.get(root)?.unmount() ?? true;
}

export async function mountTextEditor(root) {
    if (views.has(root)) return;
    const field = root.querySelector("textarea");
    const form = field?.form;
    if (!form || field.matches(":disabled") || field.readOnly || !window.FormDataEvent) return;
    const controller = new AbortController();
    const {signal} = controller;
    const on = (node, type, fn, options = {}) => node.addEventListener(type, fn, {...options, signal});
    const part = name => root.querySelector("[data-" + name + "]");
    const visual = part("visual");
    const surface = part("surface");
    const toolbar = part("toolbar");
    const buttons = [...toolbar.querySelectorAll("[data-command]")];
    const heading = buttons.find(button => button.dataset.command === "heading");
    let dialogs;
    const status = part("status");
    let loadMessage = fallbackMessage;
    let resetting = false;
    let lastNotice = {message: "", code: null};
    function renderStatus(node, message, failed) {
        node.classList.toggle("notice", failed && Boolean(message));
        node.classList.toggle("refusal", failed && Boolean(message));
        node.textContent = message;
    }
    const say = (message, code = null, failed = false) => {
        lastNotice = {message, code};
        if (dialogs?.open()) dialogs.report(message, code, failed);
        else renderStatus(status, message, failed);
    };
    const originalId = field.id;
    const required = field.required;
    let view, engine, links, commands;
    let lastSource, committed = false, composing = false, finishing = false, recovering = false;


    function detach(keepSource = true) {
        controller.abort();
        views.delete(root);
        const hadFocus = view?.hasFocus() || visual.contains(document.activeElement);
        if (view) view.destroy();
        view = null;
        visual.hidden = true;
        field.hidden = false;
        field.required = required;
        field.id = originalId;
        if (committed && keepSource && field.form) keepPlainSource(field, lastSource);
        if (hadFocus) field.focus();
    }

    function recover(words = surface.innerText) {
        if (lastSource !== undefined) field.value = lastSource;
        const review = part("review");
        // A failed conversion must never allow a pending submit to post an older draft.
        recovering = true;
        detach();
        part("words").textContent = words;
        part("recovery").hidden = false;
        field.dispatchEvent(new CustomEvent("intevia:edit", {bubbles:true}));
        say("Formatting stopped. Check your plain text and the words below before continuing.", null, true);
        const guard = new AbortController();
        const block = event => {
            event.preventDefault();
            event.stopImmediatePropagation();
            review.focus();
        };
        form.addEventListener("submit", block, {capture: true, signal: guard.signal});
        form.addEventListener("formdata", event => {
            if (field.form === form && !field.matches(":disabled")) {
                refuseTransfer(event.formData, field, field.value === normalise(lastSource ?? "") ? words : field.value);
            }
        }, {signal: guard.signal});
        const finish = () => {
            guard.abort();
            views.delete(root);
            part("recovery").hidden = true;
            say("You can continue in the plain text field.");
            field.focus();
        };
        review.addEventListener("click", finish, {once: true, signal: guard.signal});
        views.set(root, {unmount: () => false});
        field.focus();
    }

    function flush() {
        if (resetting) { say("Wait for the field to reset."); return false; }
        if (composing || finishing || view?.composing) {
            say("Finish entering this character before continuing.");
            return false;
        }
        if (!view || !committed) return !recovering;
        try {
            // Flush the pinned view's observer before reading state at a form boundary.
            view.domObserver.flush();
            if (!view) return false;
            lastSource = engine.writeEditorDocument(view.state.doc, links);
            field.value = lastSource;
            return true;
        } catch {
            if (!recovering) recover();
            return false;
        }
    }

    views.set(root, {unmount() {
        if (committed && !flush()) return false;
        detach();
        return true;
    }});

    function rove(button) {
        for (const item of buttons) item.tabIndex = item === button ? 0 : -1;
    }

    function refresh() {
        const {marks, blocks} = selectionState(view.state);
        if (part("hint")) part("hint").hidden = lastSource !== "";
        for (const button of buttons) {
            const key = button.dataset.command;
            if (key === "heading") {
                const current = [...blocks][0];
                const caption = blocks.size > 1 ? "mixed lines" :
                    current.startsWith("heading-") ? "level " + current.slice("heading-".length) : "normal text";
                button.setAttribute("aria-label", "Heading, " + caption);
            } else if (key === "link" || key === "document") {
                button.setAttribute("aria-label", marks.has("link") ? "Edit link" : button.title);
            } else {
                const value = pressed(["strong", "em"].includes(key) ? marks : blocks, key);
                button.setAttribute("aria-pressed", value);
                button.classList.toggle("primary", value === "true");
                button.classList.toggle("secondary", value !== "true");
                button.querySelector("[data-mixed]").hidden = value !== "mixed";
            }
        }
    }

    function openLink(branch) {
        engine.rememberEditorSelection(view);
        // A dialog host may claim this event and use the editor's checked commands.
        const detail = {
            restore: () => engine.restoreEditorSelection(view),
            insert(decision, label, confirmed = false) {
                if (!engine.restoreEditorSelection(view)) { say("Select the link text again.", null, true); return false; }
                const checked = engine.checkedLinkTargets([decision]);
                for (const [address, target] of checked) links.set(address, target);
                const changed = commands.link(decision.address, label, confirmed)(view.state, view.dispatch, view);
                view.focus();
                return changed;
            },
        };
        if (!root.dispatchEvent(new CustomEvent("intevia-editor-link", {bubbles: true, cancelable: true, detail}))) return;
        dialogs.link(branch);
    }

    function activate(button) {
        if (!flush()) return;
        const key = button.dataset.command;
        rove(button);
        if (key === "heading") return dialogs.heading();
        if (key === "link" || key === "document") return openLink(key === "link" ? "website" : "internal");
        if (key === "em" || key === "strong") return dialogs.style(key);
        const command = commands.block(key);
        command(view.state, view.dispatch, view);
        view.focus();
    }

    try {
        const config = JSON.parse(root.querySelector('script[type="application/json"]').textContent);
        loadMessage = config.loadMessage || fallbackMessage;
        if (config.correction || config.grammar === null) { detach(); return; }
        const [api, {EditorState, TextSelection}, {EditorView}, {editorDialogs}] = await Promise.all([
            import("./text_editor.js"), import(vendor + "prosemirror-state.js"), import(vendor + "prosemirror-view.js"), import("./text_editor_dialogs.js"),
        ]);
        if (signal.aborted || !root.isConnected) { if (!signal.aborted) detach(); return; }
        if (typeof part("dialog").showModal !== "function") { detach(); return; }
        if (document.activeElement === field) {
            // Do not replace an active native selection or composition during a slow load.
            on(field, "blur", () => { detach(); mountTextEditor(root); }, {once: true});
            return;
        }
        engine = api;
        links = engine.checkedLinkTargets(config.decisions);
        const previous = plainSources.get(field)?.source ?? config.content;
        const source = normalise(previous) === field.value ? previous : field.value;
        const read = engine.readEditorDocument({grammar: config.grammar, content: source}, links);
        if (read.mode !== "visual" || engine.writeEditorDocument(read.doc, links) !== source) {
            say(read.reason || "Use the plain text field to keep the original formatting.", null, Boolean(read.reason));
            detach();
            return;
        }
        const announce = (message, code) => say(message, code, code !== engine.editorRefusalCodes.replaceFormatting);
        const labels = [...field.labels];
        const settings = engine.editorFieldSettings(field, links, announce, () => lastNotice);
        commands = engine.editorActions(settings);
        const attributes = {class: "document-text submission-text text-editor-input", role: "textbox", "aria-multiline": "true", "aria-keyshortcuts": "Alt+F10"};
        for (const name of ["aria-label", "aria-labelledby", "aria-describedby", "aria-invalid", "aria-errormessage", "lang", "dir"]) {
            if (field.hasAttribute(name)) attributes[name] = field.getAttribute(name);
        }
        if (required) attributes["aria-required"] = "true";
        if (!attributes["aria-label"] && !attributes["aria-labelledby"] && labels.length) {
            attributes["aria-labelledby"] = labels.map((label, i) => {
                if (!label.id) label.id = originalId + "-label-" + i;
                return label.id;
            }).join(" ");
        }
        if (!attributes["aria-label"] && !attributes["aria-labelledby"]) { detach(); return; }
        if (part("hint")) {
            part("hint").id = originalId + "-hint";
            attributes["aria-describedby"] = [attributes["aria-describedby"], part("hint").id].filter(Boolean).join(" ");
        }
        const state = EditorState.create({doc: read.doc, plugins: engine.editorPlugins(settings)});
        lastSource = source;
        view = new EditorView(surface, {state, attributes,
            editable: () => !field.readOnly && !field.matches(":disabled"),
            dispatchTransaction(tr) {
            try {
                const next = this.state.apply(tr);
                const changed = this.state.doc !== next.doc;
                this.updateState(next);
                if (changed) {
                    lastSource = engine.writeEditorDocument(next.doc, links);
                    field.value = lastSource;
                    settings.accepted();
                    field.dispatchEvent(new CustomEvent("intevia:edit", {bubbles:true}));
                }
                if (committed) { refresh(); dialogs.refresh(); }
            } catch {
                if (!committed) throw new Error("Cannot mount editor.");
                recover(tr.doc.textBetween(0, tr.doc.content.size, "\n"));
            }
        }});
        dialogs = editorDialogs({root, view, form, config, engine, commands, links, TextSelection, on,
            signal, flush, say, renderStatus, selectionState, notice: () => lastNotice});
        for (const label of labels) on(label, "click", event => {
            // A wrapping label must leave toolbar buttons and headings interactive.
            if (!root.contains(event.target)) { event.preventDefault(); view.focus(); }
        });
        const tooltip = part("tooltip");
        function showTip(button) {
            tooltip.hidden = !button;
            tooltip.textContent = button?.getAttribute("aria-label") || "";
        }
        for (const button of buttons) {
            on(button, "focus", () => { rove(button); showTip(button); });
            on(button, "blur", () => showTip(null));
            on(button, "pointerenter", () => showTip(button));
            on(button, "pointerleave", () => showTip(button === document.activeElement ? button : null));
            on(button, "mousedown", event => event.preventDefault());
            on(button, "click", () => activate(button));
        }
        on(toolbar, "keydown", event => {
            if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || !buttons.includes(event.target)) return;
            const index = buttons.indexOf(event.target);
            const position = {Home: 0, End: buttons.length - 1, ArrowRight: (index + 1) % buttons.length,
                ArrowLeft: (index + buttons.length - 1) % buttons.length}[event.key];
            if (position !== undefined) { event.preventDefault(); buttons[position].focus(); }
            if (event.key === "Escape") { event.preventDefault(); view.focus(); }
        });
        on(view.dom, "keydown", event => {
            if (event.isComposing || composing || finishing || event.keyCode === 229) return;
            const key = event.key.toLowerCase();
            if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && (key === "b" || key === "i")) {
                event.preventDefault();
                event.stopImmediatePropagation();
                if (flush()) dialogs.style(key === "b" ? "strong" : "em");
            } else if (event.altKey && event.key === "F10") {
                event.preventDefault();
                buttons.find(button => button.tabIndex === 0).focus();
            } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
                event.preventDefault();
                if (flush()) openLink();
            }
        }, {capture: true});
        on(view.dom, "compositionstart", () => { composing = true; });
        on(view.dom, "compositionend", () => {
            composing = false;
            finishing = true;
            requestAnimationFrame(() => {
                finishing = false;
                if (view && !view.composing && !composing) flush();
            });
        });
        on(form, "submit", event => {
            if (field.matches(":disabled") || field.form !== form) return;
            if (dialogs.open()) {
                event.preventDefault();
                event.stopImmediatePropagation();
                say("Finish or cancel the formatting action first.");
                return;
            }
            const ready = flush();
            if (ready && (!required || field.value.length || form.noValidate || event.submitter?.formNoValidate)) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            if (ready) say(config.requiredMessage, null, true);
            if (view) view.focus();
        }, {capture: true});
        on(form, "formdata", event => {
            if (!field.name || field.matches(":disabled") || field.form !== form) return;
            if (!flush()) {
                const words = recovering ? part("words").textContent : view?.dom.innerText ?? field.value;
                refuseTransfer(event.formData, field, words);
                return;
            }
            sendSource(event.formData, field.name, lastSource);
        });
        on(form, "reset", event => {
            resetting = true;
            setTimeout(() => {
                resetting = false;
                if (event.defaultPrevented || signal.aborted || !view) return;
                detach(false);
                field.value = field.defaultValue;
                if (normalise(config.content) === field.value) keepPlainSource(field, config.content);
                mountTextEditor(root);
            }, 0);
        });
        plainSources.get(field)?.controller.abort();
        plainSources.delete(field);
        rove(buttons[0]);
        refresh();
        dialogs.refresh();
        part("dialog").id = originalId + "-formatting";
        for (const button of [heading, buttons.find(b => b.dataset.command === "link"), part("edit-number")]) {
            button.setAttribute("aria-controls", part("dialog").id);
            button.setAttribute("aria-haspopup", "dialog");
        }
        field.id = originalId + "-source";
        field.hidden = true;
        field.required = false;
        view.dom.id = originalId;
        visual.hidden = false;
        committed = true;
        on(root, "intevia:restore", event => {
            if (typeof event.detail !== "string" || recovering || dialogs.open()) return;
            // Retire this editor's history before parsing recovered source afresh.
            detach(false);
            field.value = event.detail;
            keepPlainSource(field, event.detail);
            mountTextEditor(root);
        });
        on(root, "intevia:flush", () => { if (!composing) flush(); });
    } catch {
        detach();
        say(loadMessage, null, true);
    }
}

for (const root of document.querySelectorAll("[data-text-editor]")) mountTextEditor(root);
