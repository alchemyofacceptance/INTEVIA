// Walk adapter. All parsing, editing, history and export come from the shipped modules.
import {
    checkedLinkTargets, editorActions, editorPlugins, editorSchema, originalLineSlice,
    readDocumentLines, readEditorDocument, rememberEditorSelection, restoreEditorSelection,
    writeEditorDocument,
} from "./engine/text_editor.js";
import {EditorState, TextSelection} from "./engine/vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/prosemirror-state.js";
import {EditorView} from "./engine/vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/prosemirror-view.js";

function comparable(value) {
    if (Array.isArray(value)) return value.map(comparable);
    if (value && typeof value === "object") {
        return Object.fromEntries(Object.keys(value).sort().map(key => [key, comparable(value[key])]));
    }
    return value;
}

function compare(notes, field, expected, actual) {
    if (JSON.stringify(comparable(expected)) !== JSON.stringify(comparable(actual))) {
        notes.push({field, expected, actual});
    }
}

export function observation(id, expected, actual, notes) {
    const result = {id, status: expected === actual && !notes.length ? "SAME" : "DIFFERENT"};
    if (result.status === "DIFFERENT") {
        Object.assign(result, {expected, actual, notes});
        if (typeof actual === "string" && expected !== actual) {
            const encoder = new TextEncoder();
            const a = encoder.encode(expected), b = encoder.encode(actual);
            let at = 0;
            while (at < a.length && at < b.length && a[at] === b[at]) at++;
            const hex = bytes => Array.from(bytes, value => value.toString(16).padStart(2, "0")).join(" ");
            result.utf8 = {firstDifferenceAtByte: at, expectedLength: a.length, actualLength: b.length,
                expectedBytesHex: hex(a), actualBytesHex: hex(b)};
        }
    }
    return result;
}

export function lineCase(id, pair) {
    const notes = [];
    let source = null;
    try {
        const read = readDocumentLines(pair.version);
        source = read.mode === "plain" ? read.source : writeEditorDocument(read.doc);
        compare(notes, "reader mode", pair.expectedMode, read.mode);
        compare(notes, "line tree", pair.expectedTree, read.doc?.toJSON() ?? null);
        if (pair.expectedLineSlices) {
            const slices = [];
            read.doc?.forEach(node => slices.push(originalLineSlice(node)));
            compare(notes, "source slices", pair.expectedLineSlices, slices);
        }
    } catch (error) {
        notes.push({error: error.message});
    }
    return {source, result: observation(id, pair.expectedSource, source, notes)};
}

function position(doc, [index, offset]) {
    const line = doc.child(index);
    if (offset < 0 || offset > line.textContent.length) throw new Error("Selection exceeds the line.");
    let pos = doc.resolve(0).posAtIndex(index) + 1;
    for (let n = 0; n < line.childCount; n++) {
        const child = line.child(n);
        if (!offset) break;
        if (offset < child.textContent.length) return pos + offset + (child.isText ? 0 : 1);
        offset -= child.textContent.length;
        pos += child.nodeSize;
    }
    return pos;
}

function coordinates(doc, pos) {
    const point = doc.resolve(pos);
    if (!point.depth) throw new Error("Caret outside a physical line.");
    return [point.index(0), point.node(1).textBetween(0, pos - point.start(1)).length];
}

function select(view, anchor, head) {
    const {doc, tr} = view.state;
    view.dispatch(tr.setSelection(TextSelection.create(doc, position(doc, anchor), position(doc, head))));
}

function transferData(payload) {
    return {getData(type) {
        if (type !== "text/plain") throw new Error("Transfer handler requested " + type);
        return payload[type] ?? "";
    }};
}

function domHandler(view, name, event) {
    return view.someProp("handleDOMEvents", handlers => handlers[name]?.(view, event));
}

function transfer(view, name, payload) {
    const event = {
        clipboardData: name === "paste" ? transferData(payload) : null,
        dataTransfer: name === "drop" ? transferData(payload) : null,
        clientX: 0, clientY: 0, defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
    };
    if (!domHandler(view, name, event) || !event.defaultPrevented) {
        throw new Error("The editor did not consume the " + name + " event.");
    }
}

// The pointer hit is the fixture's pre-edit position, independent of zoom,
// scrolling and line wrapping. The original method is restored synchronously.
function atPointer(view, pos, callback) {
    const descriptor = Object.getOwnPropertyDescriptor(view, "posAtCoords");
    view.posAtCoords = () => ({pos, inside: -1});
    try {
        return callback();
    } finally {
        if (descriptor) Object.defineProperty(view, "posAtCoords", descriptor);
        else delete view.posAtCoords;
    }
}

function dragSelection(view, target) {
    const source = view.state.selection;
    const at = position(view.state.doc, target);
    const event = {clientX: 0, clientY: 0, dataTransfer: new DataTransfer()};
    try {
        atPointer(view, source.from, () => domHandler(view, "dragstart", event));
        const payload = view.serializeForClipboard(source.content()).text;
        view.dom.dispatchEvent(new Event("dragover", {bubbles: true, cancelable: true}));
        atPointer(view, at, () => transfer(view, "drop", {"text/plain": payload}));
    } finally {
        domHandler(view, "dragend", event);
    }
}

function key(view, name) {
    const event = new KeyboardEvent("keydown", {key: name, code: name});
    if (!view.someProp("handleKeyDown", handler => handler(view, event))) {
        throw new Error("No editor key handler consumed " + name + ".");
    }
}

export class WriterCase {
    constructor(mount, state, allowPlain = false) {
        this.grammar = state.version.grammar;
        this.notices = [];
        this.links = checkedLinkTargets(state.decisions);
        const options = {links: this.links, announce: message => this.notices.push(message)};
        const read = readEditorDocument(state.version, this.links);
        if (read.mode !== "visual") {
            if (!allowPlain) throw new Error(read.reason || "Expected the visual editor.");
            this.plainSource = read.source;
            mount.textContent = this.plainSource;
            return;
        }
        this.commands = editorActions(options);
        this.view = new EditorView(mount, {attributes: {"aria-label": "Document text", role: "textbox",
            "aria-multiline": "true"}, state: EditorState.create({
            doc: read.doc, plugins: editorPlugins(options),
            selection: TextSelection.create(read.doc, position(read.doc, state.selection.anchor),
                position(read.doc, state.selection.head)),
        })});
    }

    export() {
        return this.view ? writeEditorDocument(this.view.state.doc, this.links) : this.plainSource;
    }

    apply(command, args) {
        const view = this.view, {state, dispatch} = view;
        switch (command) {
        case "style": case "block": case "number": case "link": case "enter":
            return this.commands[command](...args)(state, dispatch);
        case "undo": case "redo":
            return this.commands[command](state, dispatch);
        case "backspace": return key(view, "Backspace");
        case "deleteForward": return key(view, "Delete");
        case "preview": return;
        case "type":
            if (!view.someProp("handleTextInput", f => f(view, state.selection.from, state.selection.to, args[0]))) {
                throw new Error("The editor did not consume the typed text.");
            }
            return;
        case "select": return select(view, ...args);
        case "paste": return transfer(view, "paste", args[0]);
        case "drop": return atPointer(view, position(state.doc, args[0]), () => transfer(view, "drop", args[1]));
        case "dragSelection": return dragSelection(view, args[0]);
        case "remember": return rememberEditorSelection(view);
        case "restore": return restoreEditorSelection(view);
        case "appendParagraph": {
            const node = editorSchema.nodes.paragraph.create(null, editorSchema.text(args[0]));
            return dispatch(state.tr.insert(state.doc.content.size, node));
        }
        case "deleteFinalLine":
            return dispatch(state.tr.delete(state.doc.content.size - state.doc.lastChild.nodeSize, state.doc.content.size));
        case "nativeDeleteSelection": return dispatch(state.tr.deleteSelection());
        case "nativeJoin": return dispatch(state.tr.join(state.doc.resolve(0).posAtIndex(args[0])));
        default: throw new Error("Unknown fixture command " + command);
        }
    }

    step(id, a) {
        const notes = [], before = this.view.state;
        this.notices.length = 0;
        let source = null;
        try {
            const returned = this.apply(a.command, a.args);
            const {doc, selection, storedMarks} = this.view.state;
            source = this.export();
            compare(notes, "announcements", a.notice ? [a.notice] : [], this.notices);
            if (a.notice) {
                compare(notes, "refusal kept document", true, doc === before.doc);
                compare(notes, "refusal kept selection", true, selection.eq(before.selection));
            }
            if (a.selection) compare(notes, "selection", a.selection, {
                anchor: coordinates(doc, selection.anchor), head: coordinates(doc, selection.head),
            });
            if ("restored" in a) compare(notes, "bookmark restored", a.restored, returned);
            if ("typingStyle" in a) {
                const marks = storedMarks ?? selection.$from.marks();
                compare(notes, "typing style", a.typingStyle, marks[0]?.type.name ?? null);
            }
            if (a.caretBlock) {
                const block = selection.$head.node(1);
                compare(notes, "caret line", a.caretBlock, {type: block.type.name, ...block.attrs});
            }
            if (a.selectedStyle) {
                const marks = new Set();
                doc.nodesBetween(selection.from, selection.to, node => {
                    if (node.isText) marks.add(node.marks[0]?.type.name ?? null);
                });
                compare(notes, "selected style", [a.selectedStyle], [...marks]);
            }
            if (a.expectedVisualTree) compare(notes, "editor tree", a.expectedVisualTree, doc.toJSON());
            for (const [oldIndex, newIndex] of a.retainedNodes ?? []) {
                compare(notes, "retained node " + oldIndex, true, before.doc.child(oldIndex) === doc.child(newIndex));
            }
        } catch (error) {
            notes.push({error: error.message});
            try { source = this.export(); } catch (exportError) { notes.push({error: exportError.message}); }
        }
        return {source, result: observation(id, a.expectedSource, source, notes)};
    }

    destroy() { this.view?.destroy(); }
}
