// INTEVIA's editor uses ProseMirror, orderedmap, rope-sequence and w3c-keyname.
// Their MIT notices are beside the modules in the vendored directory imported below.
import {Schema} from "./vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/prosemirror-model.js";
import {Decoration, DecorationSet} from "./vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/prosemirror-view.js";

import {Plugin, PluginKey, TextSelection} from "./vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/prosemirror-state.js";
import {closeHistory, history, undo, redo} from "./vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/prosemirror-history.js";
import {keymap} from "./vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/prosemirror-keymap.js";

const simpleMarkdown = "simple Markdown 1";
const originalLines = new WeakMap();
const line = {group: "line", content: "inline*", whitespace: "pre"};

function prefixedLine(prefix) {
    return ["div", {class: "text-editor-prefixed"}, ["span", {contenteditable: "false"}, prefix], ["span", 0]];
}

export const editorSchema = new Schema({
    marks: {
        strong: {excludes: "_", toDOM: () => ["strong", 0]},
        em: {excludes: "_", toDOM: () => ["em", 0]},
        link: {
            attrs: {kind: {validate: "string"}, address: {validate: "string"}},
            excludes: "_", inclusive: false, toDOM: mark => ["span", {class: "text-editor-link", "data-kind": mark.attrs.kind}, 0],
        },
    },
    nodes: {
        doc: {content: "line+"},
        paragraph: {...line, toDOM: () => ["p", 0]},
        empty_line: {...line, toDOM: () => ["p", 0]},
        heading: {
            ...line,
            attrs: {level: {validate(level) {
                if (!Number.isInteger(level) || level < 1 || level > 6) {
                    throw new RangeError("Expected a heading level from 1 to 6.");
                }
            }}},
            toDOM(node) {
                const level = node.attrs.level;
                return level === 6 ? ["h6", {class: "heading-six"}, 0] : ["h" + (level + 1), 0];
            },
        },
        bullet_line: {...line, toDOM: () => prefixedLine("• ")},
        number_line: {
            ...line,
            attrs: {digits: {validate(digits) {
                if (typeof digits !== "string" || !digits.length || /[^0-9]/.test(digits)) {
                    throw new RangeError("Expected the typed number as ASCII digits.");
                }
            }}},
            toDOM: node => prefixedLine(node.attrs.digits + ". "),
        },
        quote_line: {...line, toDOM: () => ["blockquote", ["p", 0]]},
        literal_line: {...line, content: "text*", marks: "", toDOM: () => ["p", 0]},
        text: {group: "inline"},
        literal_span: {
            inline: true, group: "inline", content: "text*", marks: "", whitespace: "pre",
            toDOM: () => ["span", 0],
        },
    },
});

// Only the same immutable line node may reuse its source. An edit or split
// makes a new node, even when it inherits all of the original node's attributes.
export function originalLineSlice(node) {
    return originalLines.get(node);
}

function maskedSyntax(text) {
    // Match the display grammar's backslash plus one ASCII punctuation byte.
    // Two sentinels keep all UTF-16 offsets aligned with the original string.
    return text.replace(/\\[\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e]/g, "\0\0");
}

function afterPair(markers, opening, left, right) {
    let depth = 1;
    for (let pos = opening + 1; pos < markers.length; pos++) {
        if (markers[pos] === left) {
            depth++;
        } else if (markers[pos] === right) {
            depth--;
            if (depth === 0) return pos + 1;
        }
    }
    return -1;
}

function lineContent(words, markers) {
    const content = [];
    let pending = 0;
    let pos = 0;
    while ((pos = markers.indexOf("[", pos)) !== -1) {
        const image = pos > 0 && markers[pos - 1] === "!";
        const begin = image ? pos - 1 : pos;
        let end = afterPair(markers, pos, "[", "]");
        const footnote = markers[pos + 1] === "^";
        if (end !== -1 && markers[end] === "(") {
            end = afterPair(markers, end, "(", ")");
        }
        if (image || footnote || end === -1) {
            if (begin > pending) content.push(editorSchema.text(words.slice(pending, begin)));
            if (end === -1) end = words.length;
            const literal = editorSchema.text(words.slice(begin, end));
            content.push(editorSchema.node("literal_span", null, literal));
            pending = end;
        }
        pos = end;
    }
    if (pending < words.length) content.push(editorSchema.text(words.slice(pending)));
    return content;
}

function readLine(words, inline = lineContent) {
    if (!words.length) return editorSchema.node("empty_line");
    const markers = maskedSyntax(words);
    if (/<[a-zA-Z/!?]/.test(markers) || /^[ \t]*\|/.test(markers) ||
            /\|[ \t]*$/.test(markers) || markers.indexOf("|") !== markers.lastIndexOf("|")) {
        return editorSchema.node("literal_line", null, editorSchema.text(words));
    }

    const prefix = /^(#{1,6}|[0-9]+\.|-|>) /.exec(words);
    if (!prefix || !/[^ \t]/.test(words.slice(prefix[0].length))) {
        return editorSchema.node("paragraph", null, inline(words, markers));
    }
    const marker = prefix[1];
    const start = prefix[0].length;
    const content = inline(words.slice(start), markers.slice(start));
    if (marker[0] === "#") return editorSchema.node("heading", {level: marker.length}, content);
    if (marker === ">") return editorSchema.node("quote_line", null, content);
    if (marker === "-") return editorSchema.node("bullet_line", null, content);
    return editorSchema.node("number_line", {digits: marker.slice(0, -1)}, content);
}

// Supply the admitted version's {grammar, content} from the server. The plain
// control can take the exact source when a stored grammar has no visual reader.
export function readDocumentLines(version) {
    return readLines(version, lineContent);
}

function readLines({grammar, content}, inline) {
    if (typeof content !== "string") throw new TypeError("Expected the document source as text.");
    if (grammar !== simpleMarkdown) return {grammar, mode: "plain", source: content};

    const lines = [];
    const breaks = /\r\n|[\r\n]/g;
    let start = 0;
    let separator;
    do {
        separator = breaks.exec(content);
        const source = content.slice(start, separator ? separator.index : content.length);
        const ending = separator ? separator[0] : "";
        const words = start === 0 && source.startsWith("\uFEFF") ? source.slice(1) : source;
        const node = readLine(words, inline);
        originalLines.set(node, Object.freeze({source, ending}));
        if (start === 0 && source !== words) preambleLines.add(node);
        lines.push(node);
        start += source.length + ending.length;
    } while (separator);
    const doc = editorSchema.node("doc", null, lines);
    leadingBOM.set(doc, content.startsWith("\uFEFF"));
    return {grammar, mode: "visual", doc};
}

const leadingBOM = new WeakMap();
const preambleLines = new WeakSet();
const changedEndings = new WeakMap();
const protectedSource = new WeakMap();
const noLinks = new Map();
const touchingStyles = "Put a space between these two styles, or use one style.";
const styleLimit = "Keep the formatted text within 4,096 source characters.";
export const editorRefusalCodes = Object.freeze({
    replaceFormatting: "replace-formatting",
    targetLimit: "target-limit",
    fieldLength: "field-length",
});
function refuseConversion(from, to) {
    const names = {em: "italic", strong: "bold", link: "a link"};
    refuse("This change replaces " + names[from] + " with " + names[to] + ". Confirm to continue.",
        editorRefusalCodes.replaceFormatting);
}
const unrepresentable = "These words and formatting cannot be represented together in simple Markdown 1.";
const punctuationEscape = /\\([\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e])/g;
const labelControls = /[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/u;

class EditorRefusal extends Error {
    constructor(message, code) {
        super(message);
        this.code = code;
    }
}

function refuse(message, code = null) {
    throw new EditorRefusal(message, code);
}

function lengthOf(text) {
    return Array.from(text).length;
}

// Unicode White_Space plus the four information separators matches Python's isspace().
function white(char) {
    return char !== undefined && /[\p{White_Space}\u001c-\u001f]/u.test(char);
}

function unescapeWords(words) {
    return words.replace(punctuationEscape, "$1");
}

function textRun(content, words, mark) {
    if (words) content.push(editorSchema.text(words, mark ? [mark] : []));
}

function readEmphasis(words, content) {
    let pending = null;
    let start = 0;
    for (const run of maskedSyntax(words).matchAll(/\*+/g)) {
        const width = run[0].length;
        const end = run.index + width;
        if (width > 2) {
            pending = null;
        } else if (pending && pending.width === width && run.index > pending.end &&
                   run.index - pending.end <= 8192 && !white(words[run.index - 1]) &&
                   lengthOf(words.slice(pending.end, run.index)) <= 4096) {
            textRun(content, unescapeWords(words.slice(start, pending.start)));
            const mark = width === 1 ? editorSchema.marks.em : editorSchema.marks.strong;
            textRun(content, unescapeWords(words.slice(pending.end, run.index)), mark.create());
            start = end;
            pending = null;
        } else if (end < words.length && !white(words[end])) {
            pending = {width, start: run.index, end};
        }
    }
    textRun(content, unescapeWords(words.slice(start)));
}

function encodedAddress(address) {
    return address.replace(/\(/g, "%28").replace(/\)/g, "%29");
}

// The host supplies decisions from the same server profile as the renderer.
// Keys are submitted destinations. A null value is an explicit refusal.
// The server supplies site aliases, audience admission and canonical reversals;
// no hostname or permission is inferred from the page URL.
export function checkedLinkTargets(decisions) {
    const links = new Map();
    for (const {source, kind, address} of decisions) {
        if (address == null) {
            links.set(source, null);
            continue;
        }
        const canonical = encodedAddress(address);
        if (!["website", "document", "glossary"].includes(kind) ||
                /[^\x21-\x7e]|[\\[\]()]|%(?![a-f0-9]{2})|%(?:0.|1.|5c|7f)/i.test(canonical) ||
                canonical.length > 2048 || (kind === "website" ?
                    !/^https:\/\/[a-z0-9.-]+(?::[0-9]+)?\//.test(canonical) :
                    !/^\/(?!\/)/.test(canonical))) {
            throw new RangeError("Invalid server link decision.");
        }
        const target = Object.freeze({kind, address: canonical});
        links.set(source, target);
        links.set(canonical, target);
    }
    return links;
}

function candidateAddress(raw) {
    return raw.length > 0 && raw.length <= 2048 && /^[\x21-\x7e]+$/.test(raw) &&
        !/[\\[\]()]|%(?![a-f0-9]{2})|%(?:0.|1.|5c|7f)/i.test(raw) &&
        (/^https:\/\//i.test(raw) || /^\/(?!\/)/.test(raw));
}

function validLabel(raw) {
    return !!raw && lengthOf(raw) <= 160 && !white(raw[0]) && !white(raw.at(-1)) &&
        !/^[#^]/.test(raw) && !labelControls.test(raw) && !/[[\]()]/.test(maskedSyntax(raw));
}

function literalSpan(raw, visible = raw) {
    const span = editorSchema.node("literal_span", null, editorSchema.text(visible));
    protectedSource.set(span, raw);
    return span;
}

function markedContent(words, markers, links) {
    const content = [];
    let start = 0;
    for (;;) {
        const opening = markers.indexOf("[", start);
        if (opening === -1) break;
        const image = opening > start && markers[opening - 1] === "!";
        const begin = image ? opening - 1 : opening;
        readEmphasis(words.slice(start, begin), content);
        const close = afterPair(markers, opening, "[", "]");
        let end = close;
        const hasAddress = close !== -1 && markers[close] === "(";
        if (hasAddress) end = afterPair(markers, close, "(", ")");
        if (end === -1) {
            content.push(literalSpan(words.slice(begin)));
            return content;
        }
        const raw = words.slice(begin, end);
        if (!hasAddress) {
            content.push(literalSpan(raw, unescapeWords(raw)));
        } else {
            const label = words.slice(opening + 1, close - 1);
            const address = words.slice(close + 1, end - 1);
            let target;
            if (!image && validLabel(label) && candidateAddress(address)) {
                if (!links.has(address)) refuse("This link needs its server check. Use the original source.");
                target = links.get(address);
            }
            if (target) textRun(content, unescapeWords(label), editorSchema.marks.link.create(target));
            else content.push(literalSpan(raw));
        }
        start = end;
    }
    readEmphasis(words.slice(start), content);
    return content;
}

export function readEditorDocument(version, links = noLinks) {
    try {
        return readLines(version, (words, markers) => markedContent(words, markers, links));
    } catch (error) {
        if (!(error instanceof EditorRefusal)) throw error;
        return {grammar: version.grammar, mode: "plain", source: version.content, reason: error.message};
    }
}

// Generated escapes are appended directly, never passed through a second replacement.
function escapeWords(words, {label = false, beforeLink = false} = {}) {
    let output = "";
    for (let i = 0; i < words.length; i++) {
        const c = words[i];
        const escape = "\\*[]()|<".includes(c) ||
            (c === "!" && beforeLink && i === words.length - 1) ||
            ((c === "#" || c === "^") && label && i === 0);
        output += escape ? "\\" + c : c;
    }
    return output;
}

function blockPrefix(node) {
    switch (node.type.name) {
    case "heading": return "#".repeat(node.attrs.level) + " ";
    case "number_line": return node.attrs.digits + ". ";
    case "bullet_line": return "- ";
    case "quote_line": return "> ";
    default: return "";
    }
}

function trimBounds(text) {
    let start = 0, end = text.length;
    while (start < end && white(text[start])) start++;
    while (end > start && white(text[end - 1])) end--;
    return {start, end};
}

function writeMarkedLine(node, links, keepProtected) {
    // An empty block selection is provisional until the first visible content.
    const prefix = /[^ \t]/.test(node.textContent) ? blockPrefix(node) : "";
    let result = prefix;
    let previousStyle = false;
    node.forEach((child, offset, index) => {
        if (child.marks.length > 1) refuse(unrepresentable);
        const mark = child.marks[0];
        const words = child.textContent;
        if (/[\r\n]/.test(words)) refuse("Insert a line break as a separate line.");
        const next = node.maybeChild(index + 1);
        const beforeLink = next?.marks[0]?.type === editorSchema.marks.link;
        if (!mark) {
            const raw = keepProtected ? protectedSource.get(child) : undefined;
            result += raw ?? escapeWords(words, {beforeLink});
            previousStyle = false;
        } else if (mark.type === editorSchema.marks.link) {
            const {kind, address} = mark.attrs;
            if (links.get(address)?.kind !== kind || links.get(address)?.address !== address) {
                refuse("Choose a checked link destination.");
            }
            const label = escapeWords(words, {label: true});
            if (!validLabel(label)) refuse("Use a plain link label of 1 to 160 source characters.");
            result += "[" + label + "](" + address + ")";
            previousStyle = false;
        } else {
            const {start, end} = trimBounds(words);
            if (start === end) {
                result += words;
                previousStyle = false;
                return;
            }
            if (previousStyle && !start) refuse(touchingStyles);
            const encoded = escapeWords(words.slice(start, end));
            if (lengthOf(encoded) > 4096) refuse(styleLimit);
            const marker = mark.type === editorSchema.marks.strong ? "**" : "*";
            result += words.slice(0, start) + marker + encoded + marker + words.slice(end);
            previousStyle = end === words.length;
        }
    });
    // A marker and its following space can come from different inline runs.
    if (!prefix) {
        result = result.replace(/^(#{1,6}|>|-)(?= )/, "\\$1")
            .replace(/^([0-9]+)\.(?= )/, "$1\\.");
    }
    return result;
}

// Compare displayed words and marks, ignoring source-only literal wrappers and
// moving the whitespace at the edge of a styled run outside its delimiters.
function visibleContent(node) {
    const runs = [];
    function add(text, mark) {
        if (!text) return;
        const last = runs.at(-1);
        if (last && last.mark === mark) last.text += text;
        else runs.push({text, mark});
    }
    node.forEach(child => {
        const words = child.textContent;
        const mark = child.marks[0];
        if (!mark) add(words, "");
        else if (mark.type === editorSchema.marks.link) add(words, JSON.stringify(mark.attrs));
        else {
            const {start, end} = trimBounds(words);
            add(words.slice(0, start), "");
            add(words.slice(start, end), mark.type.name);
            add(words.slice(end), "");
        }
    });
    return JSON.stringify(runs);
}

function layoutKind(node) {
    return !blockPrefix(node) || !/[^ \t]/.test(node.textContent) ? "" : blockPrefix(node);
}

function checkedLine(node, links) {
    for (const keepProtected of [true, false]) {
        const source = writeMarkedLine(node, links, keepProtected);
        try {
            const back = readLine(source, (words, markers) => markedContent(words, markers, links));
            if (layoutKind(back) === layoutKind(node) && visibleContent(back) === visibleContent(node)) return source;
        } catch (error) {
            if (!(error instanceof EditorRefusal) || !keepProtected) throw error;
        }
    }
    refuse(unrepresentable);
}

export function writeEditorDocument(doc, links = noLinks) {
    let output = "";
    doc.forEach((node, offset, index) => {
        const original = originalLines.get(node);
        let source = original?.source ?? checkedLine(node, links);
        if (original && preambleLines.has(node)) source = source.slice(1);
        if (!index) {
            if (leadingBOM.get(doc)) source = "\uFEFF" + source;
            else if (source.startsWith("\uFEFF")) refuse("A leading byte-order mark cannot be shown as typed.");
        }
        // A separator belongs between two current lines. Reuse its original spelling.
        const ending = original?.ending || changedEndings.get(node) || "\n";
        output += source + (index + 1 === doc.childCount ? "" : ending);
    });
    return output;
}


// The editor exposes commands in ProseMirror's (state, dispatch) form. A
// command edits whole physical lines in one transaction. Its inverse therefore
// also carries the exact old nodes, including their source and their endings.
function pointAt(doc, pos) {
    const point = doc.resolve(pos);
    const index = Math.min(point.index(0), doc.childCount - 1);
    const node = doc.child(index);
    if (!point.depth) return {index, offset: pos === doc.content.size ? node.textContent.length : 0};
    return {index, offset: node.textBetween(0, pos - point.start(1)).length};
}

function positionOf(doc, {index, offset}) {
    let pos = 1;
    for (let i = 0; i < index; i++) pos += doc.child(i).nodeSize;
    const line = doc.child(index);
    let rest = offset;
    for (let i = 0; i < line.childCount; i++) {
        const child = line.child(i);
        if (!rest) return pos;
        const size = child.textContent.length;
        if (rest < size) return pos + rest + (child.isText ? 0 : 1);
        pos += child.nodeSize;
        rest -= size;
    }
    return pos;
}

function rangeOf(state) {
    const {from, to, anchor, head} = state.selection;
    return {a: pointAt(state.doc, from), b: pointAt(state.doc, to), backwards: anchor > head};
}

function inlineSlice(node, from = 0, to = node.textContent.length) {
    let offset = 0;
    const children = [];
    node.forEach(child => {
        const end = offset + child.textContent.length;
        if (end > from && offset < to) {
            if (from <= offset && end <= to) children.push(child);
            else textRun(children, child.textContent.slice(Math.max(0, from - offset), to - offset), child.marks[0]);
        }
        offset = end;
    });
    return children;
}

function recordedEnding(node) {
    return originalLines.get(node)?.ending ?? changedEndings.get(node);
}

// The last physical line has no outgoing separator. Use the actual break
// immediately above it, even if the last node once occupied another position.
function endingForBreak(doc, index) {
    const from = index === doc.childCount - 1 ? index - 1 : index;
    return from < 0 ? "\n" : recordedEnding(doc.child(from)) || "\n";
}

function keepEnding(from, to) {
    const ending = recordedEnding(from);
    if (ending !== undefined) changedEndings.set(to, ending);
    return to;
}

function withEnding(node, ending) {
    const existing = originalLines.get(node);
    if (ending === (existing?.ending ?? changedEndings.get(node))) return node;
    const copy = node.type.create(node.attrs, node.content, node.marks);
    if (existing) {
        originalLines.set(copy, Object.freeze({source: existing.source, ending}));
        if (preambleLines.has(node)) preambleLines.add(copy);
    } else {
        changedEndings.set(copy, ending);
    }
    return copy;
}

function rebuilt(node, children, type = node.type, attrs = node.attrs) {
    if (type === editorSchema.nodes.literal_line || type === editorSchema.nodes.empty_line) {
        type = editorSchema.nodes.paragraph;
    }
    const next = editorSchema.node(type, attrs, children);
    return next.eq(node) ? node : keepEnding(node, next);
}

function replaceLines(tr, first, last, nodes, a, b = a, backwards = false) {
    const root = tr.doc.resolve(0);
    tr.replaceWith(root.posAtIndex(first), root.posAtIndex(last + 1), nodes)
        .setMeta("inteviaReplacedLines", true);
    const start = positionOf(tr.doc, a), end = positionOf(tr.doc, b);
    tr.setSelection(TextSelection.create(tr.doc, backwards ? end : start, backwards ? start : end));
    leadingBOM.set(tr.doc, !!leadingBOM.get(tr.before));
    return tr;
}

// Split using the edited line's separator. The surviving right edge keeps
// the ending of the last replaced line, including an absent final ending.
function replaceText(tr, a, b, text, mark = null) {
    const first = tr.doc.child(a.index), last = tr.doc.child(b.index);
    const finalEnding = recordedEnding(last) ?? "";
    const rows = text.split(/\r\n|\r|\n/);
    const head = inlineSlice(first, 0, a.offset);
    const tail = inlineSlice(last, b.offset);
    const nodes = rows.map((words, i) => {
        const children = i ? [] : head;
        textRun(children, words, mark);
        const final = i === rows.length - 1;
        if (final) children.push(...tail);
        const node = i ? editorSchema.node("paragraph", null, children) : rebuilt(first, children);
        return withEnding(node, final ? finalEnding : endingForBreak(tr.doc, a.index));
    });
    const caret = {index: a.index + rows.length - 1,
        offset: rows.at(-1).length + (rows.length === 1 ? a.offset : 0)};
    const edits = tr.getMeta("inteviaTextEdits") || [];
    return replaceLines(tr, a.index, b.index, nodes, caret).setMeta("inteviaTextEdits", [...edits, {a, b, caret}]);
}

function rangePieces(state, range) {
    const pieces = [];
    for (let i = range.a.index; i <= range.b.index; i++) {
        const node = state.doc.child(i);
        const from = i === range.a.index ? range.a.offset : 0;
        const to = i === range.b.index ? range.b.offset : node.textContent.length;
        pieces.push({node, from, to, index: i});
    }
    return pieces;
}

function incrementDigits(digits) {
    const chars = digits.split("");
    for (let i = chars.length - 1; i >= 0; i--) {
        if (chars[i] !== "9") {
            chars[i] = String(Number(chars[i]) + 1);
            return chars.join("");
        }
        chars[i] = "0";
    }
    return "1" + chars.join("");
}

function linkRangeAt(state, range) {
    if (range.a.index !== range.b.index) return range;
    const node = state.doc.child(range.a.index);
    let start = 0;
    for (let i = 0; i < node.childCount; i++) {
        const child = node.child(i);
        const end = start + child.textContent.length;
        if (child.marks[0]?.type === editorSchema.marks.link &&
                range.a.offset >= start && range.b.offset <= end) {
            return {...range, a: {...range.a, offset: start}, b: {...range.b, offset: end}};
        }
        start = end;
    }
    return range;
}

function countInternal(doc) {
    const targets = new Set();
    doc.descendants(node => {
        const mark = node.marks[0];
        if (mark?.type === editorSchema.marks.link && mark.attrs.kind !== "website") {
            targets.add(mark.attrs.address);
        }
    });
    return targets.size;
}

export function editorFieldSettings(field, links, announce, notice) {
    const labels = [...field.labels];
    const namedBy = (field.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean)
        .map(id => field.ownerDocument.getElementById(id)?.textContent || "").join(" ").trim();
    const caption = namedBy || field.getAttribute("aria-label")?.trim() ||
        labels.map(label => label.textContent.trim()).join(" ");
    const fieldLabel = caption?.replace(/\s+/g, " ").replace(/:\s*$/, "").trim() || "this field";
    return {
        links, announce, fieldLabel, maxLength: field.maxLength >= 0 ? field.maxLength : Infinity,
        accepted() {
            if (notice().code === editorRefusalCodes.fieldLength) announce("", null);
        },
    };
}

function checkDocument(doc, links, maxLength, fieldLabel) {
    const source = writeEditorDocument(doc, links);
    if (Number.isFinite(maxLength) && lengthOf(source) > maxLength) {
        const limit = maxLength.toLocaleString("en-GB");
        refuse(`That text was not added: it would take ${fieldLabel} past ${limit} characters. Shorten it and try again.`,
            editorRefusalCodes.fieldLength);
    }
}

export function editorActions({links = noLinks, announce = () => {}, maxLength = Infinity, fieldLabel = "this field"} = {}) {
    function action(make, typing = false) {
        return (state, dispatch) => {
            try {
                const tr = make(state);
                if (!tr) return false;
                if (tr.docChanged) checkDocument(tr.doc, links, maxLength, fieldLabel);
                if (dispatch) {
                    if (!typing) closeHistory(tr).setMeta("inteviaEditorAction", true);
                    dispatch(tr.scrollIntoView());
                }
                return true;
            } catch (error) {
                if (!(error instanceof EditorRefusal)) throw error;
                if (dispatch) announce(error.message, error.code);
                return false;
            }
        };
    }

    function style(name, confirmed = false) {
        if (name !== "strong" && name !== "em") throw new RangeError("Unknown text style.");
        const type = editorSchema.marks[name];
        return action(state => {
            const range = rangeOf(state);
            if (state.selection.empty) {
                const existing = (state.storedMarks || state.selection.$from.marks())[0];
                if (existing && existing.type !== type && !confirmed) refuseConversion(existing.type.name, name);
                return state.tr.setStoredMarks(existing?.type === type ? [] : [type.create()])
                    .setMeta(typingStyleKey, "change");
            }
            const pieces = rangePieces(state, range);
            const selections = pieces.map(({node, from, to}) => {
                const {start, end} = trimBounds(node.textContent.slice(from, to));
                return {from: from + start, to: from + end};
            });
            const selected = pieces.flatMap(({node}, i) => inlineSlice(node, selections[i].from, selections[i].to));
            if (!selected.length) refuse("Select some words to format.");
            const remove = selected.every(child => child.marks[0]?.type === type);
            const replaced = selected.find(child => child.marks[0] && child.marks[0].type !== type);
            if (replaced && !confirmed) refuseConversion(replaced.marks[0].type.name, name);
            const nodes = pieces.map(({node}, i) => {
                const {from, to} = selections[i];
                if (from >= to) return node;
                const children = inlineSlice(node, 0, from);
                textRun(children, node.textContent.slice(from, to), remove ? null : type.create());
                children.push(...inlineSlice(node, to));
                return rebuilt(node, children);
            });
            return replaceLines(state.tr, range.a.index, range.b.index, nodes, range.a, range.b, range.backwards);
        });
    }

    function block(kind, value) {
        const type = editorSchema.nodes[kind];
        if (!["paragraph", "heading", "number_line", "bullet_line", "quote_line"].includes(kind)) {
            throw new RangeError("Unknown block.");
        }
        return action(state => {
            if (kind === "heading" && !(Number.isInteger(value) && value >= 1 && value <= 6)) refuse("Choose heading 1 to 6.");
            const range = rangeOf(state);
            const pieces = rangePieces(state, range);
            // A range ending at the start of the next line excludes that line.
            if (pieces.length > 1 && !range.b.offset) pieces.pop();
            const clear = pieces.every(({node}) => node.type === type && (kind !== "heading" || node.attrs.level === value));
            let digits = value ?? "1";
            if (kind === "number_line" && (typeof digits !== "string" || !/^[0-9]+$/.test(digits))) refuse("Enter a number using digits 0 to 9.");
            const nodes = pieces.map(({node}) => {
                if (clear || kind === "paragraph") return rebuilt(node, inlineSlice(node), editorSchema.nodes.paragraph, null);
                let attrs = null;
                if (kind === "heading") attrs = {level: value};
                if (kind === "number_line") {
                    attrs = {digits: node.type === type ? node.attrs.digits : digits};
                    digits = incrementDigits(attrs.digits);
                }
                return rebuilt(node, inlineSlice(node), type, attrs);
            });
            return replaceLines(state.tr, range.a.index, pieces.at(-1).index, nodes, range.a, range.b, range.backwards);
        });
    }

    function number(digits) {
        return action(state => {
            if (typeof digits !== "string" || !/^[0-9]+$/.test(digits)) refuse("Enter a number using digits 0 to 9.");
            const range = rangeOf(state);
            const node = state.doc.child(range.a.index);
            if (range.a.index !== range.b.index || node.type !== editorSchema.nodes.number_line) refuse("Choose one numbered line.");
            return replaceLines(state.tr, range.a.index, range.a.index, [rebuilt(node, inlineSlice(node), node.type, {digits})],
                range.a, range.b, range.backwards);
        });
    }

    function link(destination, label, confirmed = false) {
        return action(state => {
            const range = linkRangeAt(state, rangeOf(state));
            if (range.a.index !== range.b.index) refuse("Choose link text on one line.");
            const node = state.doc.child(range.a.index);
            const from = range.a.offset, to = range.b.offset;
            const selected = inlineSlice(node, from, to);
            const words = label ?? node.textContent.slice(from, to);
            let mark;
            if (destination !== null) {
                if (typeof destination !== "string" || !candidateAddress(encodedAddress(destination))) {
                    refuse("Choose a checked link destination.");
                }
                const target = links.has(destination) ? links.get(destination) : links.get(encodedAddress(destination));
                if (!target) refuse("Choose a checked link destination.");
                const replaced = selected.find(c => c.marks[0] && c.marks[0].type !== editorSchema.marks.link);
                if (replaced && !confirmed) refuseConversion(replaced.marks[0].type.name, "link");
                mark = editorSchema.marks.link.create(target);
            } else if (!selected.some(c => c.marks[0]?.type === editorSchema.marks.link)) {
                refuse("Choose a link to remove.");
            }
            if (!words || /[\r\n]/.test(words)) refuse("Use a plain link label on one line.");
            const children = inlineSlice(node, 0, from);
            if (!mark) {
                for (const child of selected) children.push(child.marks[0]?.type === editorSchema.marks.link ? child.mark([]) : child);
            } else {
                textRun(children, words, mark);
            }
            children.push(...inlineSlice(node, to));
            const end = {index: range.a.index, offset: from + (mark ? words.length : to - from)};
            const tr = replaceLines(state.tr, range.a.index, range.a.index, [rebuilt(node, children)], range.a, end, range.backwards);
            if (mark && countInternal(tr.doc) > 100 && countInternal(tr.doc) > countInternal(state.doc)) refuse("Choose an existing target or replace a link.", editorRefusalCodes.targetLimit);
            return tr;
        });
    }

    function insert(text, options = {}) {
        return action(state => {
            if (!text) refuse("There's no text to insert.");
            const range = options.at != null ? {a: pointAt(state.doc, options.at), b: pointAt(state.doc, options.at)}
                : options.from != null ? {a: pointAt(state.doc, options.from), b: pointAt(state.doc, options.to)}
                : rangeOf(state);
            const mark = options.typing ? (state.storedMarks || state.selection.$from.marks())[0] : null;
            const tr = replaceText(state.tr, range.a, range.b, text, mark);
            if (options.typing && mark) tr.setStoredMarks([mark]);
            if (options.typing && !mark && text === " " && state.selection.empty &&
                    range.a.offset === range.b.offset && range.a.index === range.b.index) {
                tr.setMeta("typedLineStart", true);
            }
            return tr;
        }, options.typing);
    }

    function moveText(text, source, at) {
        return action(state => {
            if (state.doc !== source.doc || text.replace(/\r\n?/g, "\n") !== source.words) return null;
            const {a, b} = source;
            let target = pointAt(state.doc, at);
            if (comparePoints(target, a) >= 0) {
                if (comparePoints(target, b) <= 0) return null;
                // Coordinates are in visible words. A whole-line replacement's
                // StepMap alone cannot map a pointer later on the same line.
                target = pointAfterEdit(target, b, a);
            }
            const tr = replaceText(state.tr, a, b, "");
            return replaceText(tr, target, target, text);
        });
    }

    function enter(soft = false) {
        return action(state => {
            const range = rangeOf(state);
            const {a, b} = range;
            const first = state.doc.child(a.index), last = state.doc.child(b.index);
            const head = inlineSlice(first, 0, a.offset);
            const tail = inlineSlice(last, b.offset);
            const keepList = ["bullet_line", "number_line", "quote_line"].includes(first.type.name);
            if (keepList && !head.length && !tail.length) {
                const empty = keepEnding(last, editorSchema.node("paragraph"));
                return replaceLines(state.tr, a.index, b.index, [empty], {index: a.index, offset: 0});
            }
            const type = !soft && keepList ? first.type : editorSchema.nodes.paragraph;
            const attrs = type === editorSchema.nodes.number_line ? {digits: incrementDigits(first.attrs.digits)} : null;
            const ending = endingForBreak(state.doc, a.index);
            const left = withEnding(rebuilt(first, head), ending);
            const right = keepEnding(last, editorSchema.node(type, attrs, tail));
            const nodes = [left];
            const paragraphBreak = !soft && !keepList && first.type !== editorSchema.nodes.heading;
            if (paragraphBreak) {
                nodes.push(withEnding(editorSchema.node("empty_line"), ending));
            }
            nodes.push(right);
            const caret = {index: a.index + nodes.length - 1, offset: 0};
            const tr = replaceLines(state.tr, a.index, b.index, nodes, caret)
                .setMeta("inteviaTextEdits", [{a, b, caret}]);
            if (paragraphBreak) {
                tr.setMeta(paragraphEnterKey, {range, lines: state.doc.content.cutByIndex(a.index, b.index + 1),
                    storedMarks: state.storedMarks});
            }
            return tr;
        });
    }

    function deleteBoundary(backwards) {
        return (state, dispatch) => {
            const {a, b} = rangeOf(state);
            const line = state.doc.child(a.index);
            if (!state.selection.empty) {
                if (a.index === b.index) return false;
            } else if (backwards) {
                if (a.offset !== 0) return false;
                const enter = paragraphEnterKey.getState(state);
                if (enter) {
                    action(current => {
                        const previous = enter.range;
                        return replaceLines(current.tr, previous.a.index, a.index, enter.lines,
                            previous.a, previous.b, previous.backwards)
                            .setStoredMarks(enter.storedMarks)
                            .setMeta("inteviaTextEdits", [{a: previous.a, b: a, caret: previous.b}]);
                    })(state, dispatch);
                    return true;
                }
                if (a.index === 0) return true;
                const above = state.doc.child(a.index - 1);
                if (above.content.size && ["bullet_line", "number_line", "quote_line"].includes(line.type.name)) {
                    block("paragraph")(state, dispatch);
                    return true;
                }
                a.index--;
                a.offset = above.textContent.length;
            } else {
                if (b.offset !== line.textContent.length) return false;
                if (b.index + 1 === state.doc.childCount) return true;
                b.index++;
                b.offset = 0;
            }
            if (state.selection.empty && !state.doc.child(a.index).content.size) {
                // Delete just the empty block. The surviving node retains its
                // original Markdown, structural attributes, marks and ending.
                action(current => replaceLines(current.tr, a.index, a.index, [], a)
                    .setMeta("inteviaTextEdits", [{a, b, caret: a}]))(state, dispatch);
            } else {
                action(current => replaceText(current.tr, a, b, ""))(state, dispatch);
            }
            return true;
        };
    }

    return {style, block, number, link, insert, enter, moveText,
        backspace: deleteBoundary(true), deleteForward: deleteBoundary(false),
        undo: editorUndo, redo: editorRedo};
}


// ProseMirror history records document steps. A caret-only style change is
// provisional and has no step; undo it first while the caret is still there.
const paragraphEnterKey = new PluginKey("inteviaParagraphEnter");
const typingStyleKey = new PluginKey("inteviaTypingStyle");
const noStyleHistory = {past: [], future: []};

function typingStyleState(tr, previous, oldState) {
    const intent = tr.getMeta(typingStyleKey);
    const marks = oldState.storedMarks;
    if (intent === "change") return {past: [...previous.past, marks], future: []};
    if (intent === "undo") return {past: previous.past.slice(0, -1), future: [...previous.future, marks]};
    if (intent === "redo") return {past: [...previous.past, marks], future: previous.future.slice(0, -1)};
    return tr.docChanged || tr.selectionSet ? noStyleHistory : previous;
}

function historyCommand(intent, fallback) {
    return (state, dispatch) => {
        const history = typingStyleKey.getState(state);
        const stack = intent === "undo" ? history?.past : history?.future;
        if (!stack?.length) return fallback(state, dispatch);
        if (dispatch) dispatch(state.tr.setStoredMarks(stack.at(-1)).setMeta(typingStyleKey, intent));
        return true;
    };
}
const editorUndo = historyCommand("undo", undo);
const editorRedo = historyCommand("redo", redo);

const bookmarkKey = new PluginKey("inteviaEditorBookmark");
const ancestors = new WeakMap();

function carryLayout(state, tr) {
    if (!tr.docChanged) return;
    leadingBOM.set(tr.doc, !!leadingBOM.get(state.doc));
    if (tr.getMeta("inteviaReplacedLines")) return;
    const current = new Map();
    const shared = new Set();
    const rightEdges = new Map();
    tr.doc.forEach((node, pos) => current.set(pos, node));
    state.doc.forEach((node, pos) => {
        shared.add(node);
        rightEdges.set(tr.mapping.map(pos + node.nodeSize, -1), node);
    });
    state.doc.forEach((old, pos) => {
        const start = tr.mapping.map(pos, -1);
        const node = current.get(start);
        if (!node || shared.has(node) || originalLines.has(node)) return;
        const endingLine = rightEdges.get(start + node.nodeSize) ?? old;
        const original = originalLines.has(old) ? old : ancestors.get(old);
        if (original && !ancestors.has(node)) {
            ancestors.set(node, original);
            if (node.eq(original) && recordedEnding(original) === recordedEnding(endingLine)) {
                originalLines.set(node, originalLines.get(original));
                if (preambleLines.has(original)) preambleLines.add(node);
            }
        }
        if (!changedEndings.has(node)) keepEnding(endingLine, node);
    });
}

// Dialogs may use this bookmark without retaining an old numeric position.
// Edits intersecting the saved range invalidate it rather than styling new text.
export function rememberEditorSelection(view) {
    view.dispatch(view.state.tr.setMeta(bookmarkKey, "save"));
}

export function restoreEditorSelection(view) {
    const saved = bookmarkKey.getState(view.state);
    if (!saved) return false;
    const selection = saved.resolve(view.state.doc);
    const tr = view.state.tr;
    if (!selection.eq(view.state.selection)) tr.setSelection(selection);
    view.dispatch(tr.setMeta(bookmarkKey, "clear"));
    return true;
}

function comparePoints(a, b) {
    return a.index - b.index || a.offset - b.offset;
}

function pointAfterEdit(point, oldEnd, newEnd) {
    if (point.index === oldEnd.index) {
        return {index: newEnd.index, offset: newEnd.offset + point.offset - oldEnd.offset};
    }
    return {index: point.index + newEnd.index - oldEnd.index, offset: point.offset};
}

// A move replaces two ranges in one transaction. Track untouched selections
// through both edits, even when they share a physical line with the move.
function mapAcrossTextEdits(selection, tr, edits) {
    let first = pointAt(tr.before, selection.from);
    let last = pointAt(tr.before, selection.to);
    for (const {a, b, caret} of edits) {
        if (selection.empty && comparePoints(first, a) >= 0 && comparePoints(first, b) <= 0) return null;
        if (comparePoints(last, a) > 0 && comparePoints(first, b) < 0) return null;
        if (comparePoints(first, b) >= 0) {
            first = pointAfterEdit(first, b, caret);
            last = pointAfterEdit(last, b, caret);
        }
    }
    return remadeBookmark(tr, selection, positionOf(tr.doc, first), positionOf(tr.doc, last));
}

function remadeBookmark(tr, previous, from, to) {
    if (!tr.before.slice(previous.from, previous.to).eq(tr.doc.slice(from, to))) return null;
    const backwards = previous.anchor > previous.head;
    return TextSelection.create(tr.doc, backwards ? to : from, backwards ? from : to).getBookmark();
}

function mapBookmark(tr, saved, oldState) {
    const request = tr.getMeta(bookmarkKey);
    if (request === "clear") return null;
    if (request === "save") return tr.selection.getBookmark();
    if (!saved || !tr.docChanged) return saved;
    const prev = saved.resolve(oldState.doc);
    const edits = tr.getMeta("inteviaTextEdits");
    if (edits) return mapAcrossTextEdits(prev, tr, edits);
    let {from, to} = prev;
    for (const step of tr.mapping.maps) {
        let touched = false;
        step.forEach((start, end) => {
            if (from === to ? start <= from && end >= from : start < to && end > from) touched = true;
        });
        if (touched) return null;
        from = step.map(from, 1);
        to = step.map(to, -1);
    }
    // Mark-only steps may have an empty StepMap.
    return remadeBookmark(tr, prev, from, to);
}

function outsideAddresses(doc) {
    const widgets = [];
    doc.descendants((node, pos) => {
        const mark = node.marks[0];
        if (mark?.type !== editorSchema.marks.link || mark.attrs.kind !== "website") return;
        const address = mark.attrs.address;
        widgets.push(Decoration.widget(pos + node.nodeSize, view => {
            const label = view.dom.ownerDocument.createElement("bdi");
            label.contentEditable = "false";
            label.className = "text-editor-address";
            label.textContent = " (" + address + ")";
            return label;
        }, {key: address, side: -1, marks: [], ignoreSelection: true}));
    });
    return DecorationSet.create(doc, widgets);
}

// Install on the editor state before mounting the view. The early DOM handlers
// consume paste/drop before ProseMirror's default clipboard HTML parser runs.
export function editorPlugins({links = noLinks, announce = () => {}, maxLength = Infinity, fieldLabel = "this field"} = {}) {
    const commands = editorActions({links, announce, maxLength, fieldLabel});
    // Keep the drag origin local to its view. Dropping in another field is a
    // plain insertion and cannot delete that field's current selection.
    const dragSources = new WeakMap();
    function startDrag(view, event) {
        dragSources.delete(view);
        const {doc, selection} = view.state;
        if (!view.editable || selection.empty || !event.dataTransfer) return false;
        const hit = view.posAtCoords({left: event.clientX, top: event.clientY});
        if (!hit || hit.pos < selection.from || hit.pos > selection.to) return false;
        const range = rangeOf(view.state);
        const words = rangePieces(view.state, range)
            .map(({node, from, to}) => node.textContent.slice(from, to)).join("\n");
        dragSources.set(view, {doc, selection, ...range, words});
        // The view supplies the drag image and performs its normal mouse cleanup.
        return false;
    }

    function transfer(view, event, drop) {
        event.preventDefault();
        const source = drop && dragSources.get(view);
        if (drop) dragSources.delete(view);
        if (!view.editable) return true;
        const data = drop ? event.dataTransfer : event.clipboardData;
        const words = data?.getData("text/plain") || "";
        if (!words) {
            announce("There's no text to insert.");
            return true;
        }
        let at;
        if (drop) {
            const hit = view.posAtCoords({left: event.clientX, top: event.clientY});
            if (!hit) return true;
            at = hit.pos;
        }
        const command = source ? commands.moveText(words, source, at) : commands.insert(words, {at});
        command(view.state, view.dispatch);
        return true;
    }
    const consume = command => (state, dispatch) => {
        command(state, dispatch);
        return true;
    };
    return [
        new Plugin({
            key: bookmarkKey,
            state: {init: () => null, apply: mapBookmark},
            filterTransaction(tr, state) {
                if (!tr.docChanged) return true;
                try {
                    carryLayout(state, tr);
                    checkDocument(tr.doc, links, maxLength, fieldLabel);
                    return true;
                } catch (error) {
                    if (!(error instanceof EditorRefusal)) throw error;
                    announce(error.message, error.code);
                    return false;
                }
            },
            appendTransaction(transactions, _oldState, state) {
                // A separate history event lets undo recover the literal prefix and caret.
                if (transactions.at(-1)?.getMeta("typedLineStart")) {
                    const {index, offset} = pointAt(state.doc, state.selection.from);
                    const line = state.doc.child(index);
                    const marker = line.textContent.slice(0, offset);
                    const type = marker === "> " ? "quote_line" : marker === "- " ? "bullet_line" :
                        marker === "1. " ? "number_line" : null;
                    if (type && line.type.name === "paragraph" && line.firstChild?.isText &&
                            !line.firstChild.marks.length && line.firstChild.text.startsWith(marker)) {
                        const node = rebuilt(line, inlineSlice(line, offset, line.textContent.length),
                            editorSchema.nodes[type], type === "number_line" ? {digits: "1"} : null);
                        const tr = replaceLines(state.tr, index, index, [node], {index, offset: 0});
                        return closeHistory(tr).setTime(0).setMeta("inteviaEditorAction", true);
                    }
                }
                if (transactions.some(tr => tr.getMeta("inteviaEditorAction"))) return closeHistory(state.tr);
                return null;
            },
            props: {
                decorations: state => outsideAddresses(state.doc),
                clipboardTextSerializer(_slice, view) {
                    const source = dragSources.get(view);
                    if (source?.selection === view.state.selection) return source.words;
                },
                handleDOMEvents: {
                    beforeinput(view, event) {
                        if (!view.editable) return false;
                        const deletion = {deleteContentBackward: commands.backspace,
                            deleteContentForward: commands.deleteForward}[event.inputType];
                        if (deletion) {
                            if (event.isComposing || view.composing || !event.cancelable) return false;
                            if (!deletion(view.state, view.dispatch)) return false;
                            event.preventDefault();
                            return true;
                        }
                        const command = {historyUndo: editorUndo, historyRedo: editorRedo}[event.inputType];
                        if (!command) return false;
                        event.preventDefault();
                        command(view.state, view.dispatch);
                        return true;
                    },
                    paste: (view, event) => transfer(view, event, false),
                    dragstart: startDrag,
                    dragend(view) {
                        dragSources.delete(view);
                        return false;
                    },
                    drop: (view, event) => transfer(view, event, true),
                },
                handleTextInput(view, from, to, text) {
                    if (view.composing) return false;
                    commands.insert(text, {typing: true, from, to})(view.state, view.dispatch);
                    // A refusal has already been announced; consume the native insertion too.
                    return true;
                },
            },
        }),
        new Plugin({
            key: paragraphEnterKey,
            state: {
                init: () => null,
                apply(tr, previous) {
                    const enter = tr.getMeta(paragraphEnterKey);
                    if (enter) return enter;
                    // A history group boundary is bookkeeping, not an intervening edit.
                    return tr.docChanged || tr.selectionSet || tr.storedMarksSet ? null : previous;
                },
            },
        }),
        new Plugin({key: typingStyleKey, state: {init: () => noStyleHistory, apply: typingStyleState}}),
        keymap({"Enter": consume(commands.enter()), "Shift-Enter": consume(commands.enter(true)),
            "Backspace": commands.backspace, "Delete": commands.deleteForward,
            "Mod-b": consume(commands.style("strong")), "Mod-i": consume(commands.style("em")),
            "Mod-z": editorUndo, "Shift-Mod-z": editorRedo, "Mod-y": editorRedo}),
        history(),
    ];
}

