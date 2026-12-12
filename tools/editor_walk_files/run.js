let lineCase, observation, WriterCase;

const el = id => document.getElementById(id);
const cases = new Map(), displays = new Map();
let identity, active, nextAction = 0, report, generation = 0;
const pad = (n, width) => String(n).padStart(width, "0");
const stepId = (entry, i) => entry.id + "/" + pad(i + 1, 2) + "-" + entry.pair.actions[i].command;
const json = value => JSON.stringify(value);
const pretty = value => JSON.stringify(value, null, 2);
const selected = () => cases.get(el("cases").value);
function option(select, id, label = id) { select.add(new Option(label, id)); }
async function getJSON(name, options = {}) {
    const response = await fetch(name, {cache: "no-store", ...options});
    if (!response.ok) throw new Error(name + " returned HTTP " + response.status);
    return response.json();
}

function addCase(id, kind, pair) {
    if (cases.has(id)) throw new Error("Duplicate fixture ID " + id);
    cases.set(id, {id, kind, pair});
    option(el("cases"), id);
}

async function load() {
    ({lineCase, observation, WriterCase} = await import("./cases.js"));
    const {pickerDestination} = await import("./engine/text_editor_dialogs.js");
    const host = el("picker-host");
    if (host.action !== host.elements.namedItem("action") ||
        pickerDestination(host).href !== new URL("./render/?picker=1", window.location.href).href) {
        throw new Error("A publication button named action changed the address of the picker request.");
    }
    identity = await getJSON("identity.json");
    const [line, writer, extra, display] = await Promise.all(
        ["line.json", "writer.json", "additional.json", "display.json"].map(name => getJSON(name)));
    for (const row of [...display.line, ...display.writer, ...display.walk]) {
        if (displays.has(row.id)) throw new Error("Duplicate display ID " + row.id);
        displays.set(row.id, row);
    }
    line.pairs.forEach((p, i) => addCase("L" + pad(i + 1, 3) + "-" + p.id, "line", p));
    extra.reader.forEach(p => addCase(p.id, "line", p));
    writer.pairs.forEach((p, i) => addCase("W" + pad(i + 1, 3) + "-" + p.id, "writer", p));
    extra.writer.forEach(p => addCase(p.id, "writer", p));
    for (const row of display.walk) {
        addCase(row.id, "manual", {version: {grammar: row.grammar, content: ""}});
    }
    const covered = new Set();
    for (const entry of cases.values()) {
        const ids = entry.kind === "writer" ? entry.pair.actions.map((a, i) => stepId(entry, i)) : [entry.id];
        for (const [i, id] of ids.entries()) {
            if (!displays.has(id) || covered.has(id)) throw new Error("Unmatched fixture ID " + id);
            if (entry.kind !== "manual") {
                const pair = entry.kind === "writer" ? entry.pair.actions[i] : entry.pair;
                if (typeof pair.expectedSource !== "string" || pair.expectedSource !== displays.get(id).markdown) {
                    throw new Error("The pair and display fixture disagree on the Markdown for " + id);
                }
            }
            covered.add(id);
        }
    }
    if (covered.size !== displays.size) throw new Error("The action fixtures and display IDs differ.");
    el("manual").disabled = false;
    el("run").disabled = false;
    el("summary").textContent = "Ready to run " + (cases.size - display.walk.length) + " cases.";
    choose();
}

function observed(id, expected, fn) {
    try { return fn(); }
    catch (error) {
        return {source: null, result: observation(id, expected, null, [{error: error.message}])};
    }
}

function runCase(entry, mount) {
    const {id, pair} = entry;
    const records = [];
    function record(expected, {source, result}) {
        records.push({...result, expected, actual: source});
    }
    if (entry.kind === "line") {
        record(pair.expectedSource, lineCase(id, pair));
    } else {
        let writer, setupError;
        try { writer = new WriterCase(mount, pair.state); }
        catch (error) { setupError = error; }
        try {
            for (const [i, a] of pair.actions.entries()) {
                const key = stepId(entry, i);
                record(a.expectedSource, observed(key, a.expectedSource, () => {
                    if (setupError) throw setupError;
                    return writer.step(key, a);
                }));
            }
        } finally {
            writer?.destroy();
            mount.replaceChildren();
        }
    }
    return {id, status: records.every(r => r.status === "SAME") ? "SAME" : "DIFFERENT", records};
}

function showResult(row) {
    const li = document.createElement("li");
    const details = document.createElement("details");
    const title = document.createElement("summary");
    title.textContent = row.status + " · " + row.id;
    const output = document.createElement("pre");
    output.textContent = row.records.map(r => r.status === "SAME" ? r.id + " SAME" : pretty(r)).join("\n");
    details.append(title, output);
    li.append(details);
    el("results").append(li);
}

async function runAll() {
    el("run").disabled = true;
    el("manual").disabled = true;
    el("copy").disabled = true;
    el("copyText").hidden = true;
    el("results").replaceChildren();
    el("error").textContent = "";
    const all = [...cases.values()].filter(entry => entry.kind !== "manual");
    const mount = document.createElement("div");
    mount.className = "batch-editor";
    mount.setAttribute("aria-hidden", "true");
    document.body.append(mount);
    report = {browser: navigator.userAgent, inputs: identity, pickerActionButton: "SAME", cases: []};
    let same = 0;
    try {
        for (const entry of all) {
            let row;
            try {
                row = runCase(entry, mount);
            } catch (error) {
                mount.replaceChildren();
                const expected = entry.kind === "line" ? [[entry.id, entry.pair.expectedSource]]
                    : entry.pair.actions.map((action, i) => [stepId(entry, i), action.expectedSource]);
                row = {id: entry.id, status: "DIFFERENT", records: expected.map(([id, source]) =>
                    observation(id, source, null, [{error: error.message}]))};
            }
            report.cases.push(row);
            if (row.status === "SAME") same++;
            showResult(row);
            const n = report.cases.length;
            report.summary = n + " cases run · " + same + " SAME · " + (n - same) + " DIFFERENT";
            el("summary").textContent = report.summary;
            if (n % 8 === 0) await new Promise(resolve => setTimeout(resolve, 0));
        }
    } finally {
        mount.remove();
        el("run").disabled = false;
        el("copy").disabled = !report.cases.length;
        el("manual").disabled = false;
    }
}

function clearCapture() {
    generation++;
    for (const id of ["export", "html", "preview", "compare", "error"]) el(id).replaceChildren();
}

function choose() {
    const entry = selected(), {pair} = entry;
    const state = pair.state ?? pair;
    el("stored").value = json(state.version.content);
    const menu = el("expected");
    menu.replaceChildren();
    if (entry.kind === "writer") pair.actions.forEach((a, i) => option(menu, stepId(entry, i)));
    else option(menu, entry.id);
    openStored();
}

function openStored() {
    clearCapture();
    active?.destroy();
    active = null;
    el("step").disabled = el("capture").disabled = el("bold").disabled = true;
    el("editor").replaceChildren();
    nextAction = 0;
    const entry = selected(), state = entry.pair.state ?? entry.pair;
    const content = JSON.parse(el("stored").value);
    if (typeof content !== "string") throw new Error("Enter a JSON string for the stored source.");
    const atStart = {anchor: [0, 0], head: [0, 0]};
    active = new WriterCase(el("editor"), {
        version: {...state.version, content}, decisions: state.decisions ?? [],
        selection: state.version.content === content ? state.selection ?? atStart : atStart,
    }, true);
    el("expected").selectedIndex = 0;
    el("action").textContent = entry.kind === "writer" ? "Ready for action 1 · " + entry.pair.actions[0].command
        : "Stored source opened.";
    el("step").disabled = entry.kind !== "writer" || !active.view;
    el("bold").disabled = !active.view;
    el("capture").disabled = false;
}

function advance() {
    clearCapture();
    const entry = selected();
    const a = entry.pair.actions[nextAction];
    const {result, source} = active.step(stepId(entry, nextAction), a);
    el("expected").selectedIndex = nextAction++;
    el("export").textContent = "Expected " + json(a.expectedSource) + "\nActual   " + json(source);
    el("action").textContent = result.status + " · " + result.id +
        (result.notes?.length ? "\n" + pretty(result.notes) : "");
    el("step").disabled = nextAction >= entry.pair.actions.length;
}

async function capture() {
    clearCapture();
    const current = generation, row = displays.get(el("expected").value);
    const actual = active.export();
    const result = observation(row.id, row.markdown, actual, []);
    el("export").textContent = "Expected " + json(row.markdown) + "\nActual   " + json(actual);
    el("compare").textContent = "Markdown " + result.status + " · rendering captured bytes…";
    const {html} = await getJSON("./render/", {
        method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": el("csrf").value},
        body: json({source: actual, grammar: active.grammar}),
    });
    if (generation !== current) return;
    // Preview uses the server-rendered fragment. Its inert links cannot navigate.
    el("preview").innerHTML = html;
    el("html").textContent = "Expected " + json(row.html) + "\nActual   " + json(html);
    el("compare").textContent = "Markdown " + result.status + " · server HTML " +
        (row.html === html ? "SAME" : "DIFFERENT") + " · " + row.id;
}

async function copyReport() {
    const full = pretty(report);
    try {
        await navigator.clipboard.writeText(full);
        el("error").textContent = "Full result copied.";
    } catch {
        const text = el("copyText");
        text.hidden = false;
        text.value = full;
        text.select();
        el("error").textContent = "The full result is selected. Use the browser’s Copy command.";
    }
}

function bind(id, type, fn) {
    el(id).addEventListener(type, async () => {
        try { await fn(); }
        catch (error) { el("error").textContent = error.message; }
    });
}
bind("run", "click", runAll);
bind("copy", "click", copyReport);
bind("cases", "change", choose);
bind("open", "click", openStored);
bind("step", "click", advance);
bind("expected", "change", clearCapture);
bind("capture", "click", capture);
el("bold").addEventListener("mousedown", event => event.preventDefault());
bind("bold", "click", () => {
    active.apply("style", ["strong"]);
    active.view.focus();
});
load().catch(error => { el("summary").textContent = "Could not load the walk. " + error.message; });
