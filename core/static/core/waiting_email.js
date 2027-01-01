"use strict";
// The code stands after the # and never reaches a server's log. Opening the address changes nothing: the person presses.
const stopping = document.querySelector("[data-stop]");
if (stopping && stopping.elements.code && location.hash.length > 1) {
    stopping.elements.code.value = location.hash.slice(1);
    stopping.querySelector("[data-paste]").hidden = true;
    history.replaceState(null, "", location.pathname);
}
