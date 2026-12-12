"""Bind a whitespace-preserving multi-line field to the shared visual editor."""

import json
from dataclasses import dataclass
from uuid import uuid4

from django import forms
from django.core.exceptions import ValidationError


@dataclass(frozen=True)
class UnusableEditorText:
    message: str
    words: str
    received: str = ""

    def __str__(self):
        raise ValidationError(self.message, code="editor_transport")


class TextEditor(forms.Textarea):
    template_name = "core/components/text_editor.html"
    hint = ""
    inline_hint = True
    required_message = "Enter some text."
    load_message = "The formatting controls couldn’t load. You can still write in the plain text field."

    limit_message = "This text already links to 100 different INTEVIA destinations. Choose one already used or replace a link."
    removed_message = "Link removed. The words are still in the text."

    def __init__(self, *, grammar, decisions=(), picker_url=None, attrs=None, hint=None,
                 required_message=None, load_message=None):
        super().__init__(attrs)
        if hint is not None:
            self.hint = hint
        if required_message is not None:
            self.required_message = required_message
        if load_message is not None:
            self.load_message = load_message
        self.grammar = grammar
        self.decisions = tuple(decisions)
        self.picker_url = picker_url

    def get_context(self, name, value, attrs):
        refused = value if isinstance(value, UnusableEditorText) else None
        context = super().get_context(name, refused.words if refused else value, attrs)
        widget = context["widget"]
        widget["attrs"].setdefault("id", "text-" + uuid4().hex)
        widget["received"] = refused.received if refused else ""
        widget["editor_config"] = {
            "grammar": None if refused else self.grammar,
            "pickerUrl": self.picker_url,
            "content": widget["value"] or "",
            "decisions": self.decisions,
            "hint": self.hint if self.inline_hint else "",
            "requiredMessage": self.required_message,
            "loadMessage": self.load_message,
            "correction": bool(refused),
            "limitMessage": self.limit_message,
            "removedMessage": self.removed_message,
        }
        return context

    def value_from_datadict(self, data, files, name):
        value = super().value_from_datadict(data, files, name)
        marker = name + "__encoding"
        if marker not in data:
            return value
        raw = value if isinstance(value, str) else ""
        if data.get(marker) == "not-ready":
            return UnusableEditorText("Finish entering or checking your text, then submit it again.", raw)
        error = "The text could not be read. Check the received text and enter the words you want to keep."
        if data.get(marker) != "json-string":
            return UnusableEditorText(error, "", raw)
        try:
            source = json.loads(raw)
        except (ValueError, RecursionError):
            return UnusableEditorText(error, "", raw)
        if not isinstance(source, str):
            return UnusableEditorText(error, "", raw)
        try:
            source.encode("utf-8")
        except UnicodeEncodeError:
            words = source.encode("utf-8", "backslashreplace").decode("utf-8")
            return UnusableEditorText("An incomplete character is shown as an escape. Replace it and submit again.", words)
        return source


class TextEditorField(forms.CharField):
    def __init__(self, *, grammar="simple Markdown 1", decisions=(), picker_url=None, **kwargs):
        widget = kwargs.pop("widget", None)
        if widget is None:
            widget = TextEditor(grammar=grammar, decisions=decisions, picker_url=picker_url)
        elif not isinstance(widget, TextEditor):
            raise TypeError("TextEditorField needs a TextEditor widget.")
        kwargs["widget"] = widget
        kwargs["strip"] = False
        super().__init__(**kwargs)

    def to_python(self, value):
        if isinstance(value, UnusableEditorText):
            raise ValidationError(value.message, code="editor_transport")
        return super().to_python(value)
