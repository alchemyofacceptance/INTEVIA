// Keep a Suggestion's separate word records literal, without discarding an editor's source.
import {mountTextEditor, unmountTextEditor} from "./text_editor_widget.js";

for (const form of document.querySelectorAll("[data-discussion-start]")) {
    const type = form.elements.type;
    if (!type || type.tagName !== "SELECT") continue;
    const marker = form.elements.grammar;
    const root = form.querySelector("[data-text-editor]");
    const configNode = root.querySelector('script[type="application/json"]');
    const field = root.querySelector("textarea");
    let previous = type.value;
    type.addEventListener("change", () => {
        const format = type.value === "SUGGESTION" ? "plain" : "simple Markdown 1";
        if (marker.value !== format) {
            if (!unmountTextEditor(root)) {
                type.value = previous;
                return;
            }
            marker.value = format;
            const config = JSON.parse(configNode.textContent);
            config.grammar = format === "plain" ? null : format;
            config.content = field.value;
            // Never reuse permission decisions from a different source.
            config.decisions = [];
            configNode.textContent = JSON.stringify(config);
            root.querySelector("[data-status]").textContent = "";
            if (format !== "plain") mountTextEditor(root);
        }
        previous = type.value;
    });
}
