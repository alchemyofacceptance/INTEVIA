// U7-PAGE-06. Run against the same checked-in modules as the visual editor.
import {EditorState} from "../core/static/core/vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/prosemirror-state.js";
import {editorActions, editorFieldSettings, editorPlugins, readEditorDocument} from "../core/static/core/text_editor.js";

function check(ok, message) {
    if (!ok) throw new Error(message);
}
for (const [prefix, type] of [["> ", "quote_line"], ["- ", "bullet_line"], ["1. ", "number_line"]]) {
    const {doc} = readEditorDocument({grammar: "simple Markdown 1", content: ""});
    let state = EditorState.create({doc, plugins: editorPlugins()});
    const dispatch = tr => { state = state.apply(tr); };
    const cmd = editorActions();
    const typeIn = text => {
        for (const char of text) check(cmd.insert(char, {typing: true})(state, dispatch), prefix);
    };
    typeIn(prefix);
    check(state.doc.firstChild.type.name === type && !state.doc.textContent, "Convert " + type);
    check(cmd.undo(state, dispatch) && state.doc.textContent === prefix &&
          state.doc.firstChild.type.name === "paragraph", "Restore " + type);
    typeIn("words " + prefix);
    check(state.doc.firstChild.type.name === "paragraph", "Mid-line " + type);
}

// C1-1190. The action and the transaction filter use the same field-specific refusal.
for (const [fieldLabel, maxLength, printed] of [
    ["About this course", 4096, "4,096"], ["Learning objectives", 1234, "1,234"]
]) {
    let notice = {};
    const field = {labels: [{textContent: fieldLabel + ":"}], maxLength, getAttribute: () => null};
    const say = (message, code) => { notice = {message, code}; };
    const settings = editorFieldSettings(field, undefined, say, () => notice);
    const {doc} = readEditorDocument({grammar: "simple Markdown 1", content: ""});
    let state = EditorState.create({doc, plugins: editorPlugins(settings)});
    const dispatch = tr => {
        const prior = state.doc;
        state = state.apply(tr);
        if (state.doc !== prior) settings.accepted();
    };
    const expected = `That text was not added: it would take ${fieldLabel} past ${printed} characters. Shorten it and try again.`;
    const over = "x".repeat(maxLength + 1);
    const actions = editorActions(settings);
    check(!actions.insert(over)(state, dispatch), "The editor accepted too much text.");
    check(notice.message === expected && !state.doc.textContent, "The action lost the field or limit.");
    notice = {};
    dispatch(state.tr.insertText(over));
    check(notice.message === expected && !state.doc.textContent, "Direct typing bypassed the length refusal.");
    check(actions.insert(over.slice(1))(state, dispatch) && state.doc.textContent.length === maxLength,
          "The editor must accept exactly the field limit after a refusal.");
    check(notice.message === "", "An accepted change must clear the length refusal.");
}
