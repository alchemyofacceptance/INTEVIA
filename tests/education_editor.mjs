// U7-PAGE-06. Run against the same checked-in modules as the visual editor.
import {EditorState} from "../core/static/core/vendor/prosemirror/a7057feb7da8f2bc413baad5f9d408481026eca4cd4e2951e2d9c5dcbaeda986/prosemirror-state.js";
import {editorActions, editorPlugins, readEditorDocument} from "../core/static/core/text_editor.js";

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
