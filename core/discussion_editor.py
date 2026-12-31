"""Source transport for Discussion using the same field as the Library."""
from django.urls import reverse
from core.text_editor_field import TextEditorField, UnusableEditorText
from src.intevia.services import discussion, text_display
from src.intevia.services.discussion_posts import PLAIN

MARKDOWN = text_display.SIMPLE_MARKDOWN_1


def _values(data, name):
    return data.getlist(name) if hasattr(data, "getlist") else [data[name]] if name in data else []


def grammar(data, default=PLAIN):
    values = _values(data, "grammar")
    if not values:
        return default
    if len(values) != 1 or values[0] not in (PLAIN, MARKDOWN):
        raise discussion.DiscussionRefused(code="form")
    return values[0]


def received(data, files=None):
    """Decode the shared JSON-string transport without stripping entered words."""
    return TextEditorField().widget.value_from_datadict(data, files or {}, "markdown")


def source(data, files=None):
    if len(_values(data, "markdown")) != 1 or len(_values(data, "markdown__encoding")) > 1:
        raise discussion.DiscussionRefused(code="form")
    value = received(data, files)
    if isinstance(value, UnusableEditorText):
        raise discussion.DiscussionRefused(code="DISC_POST_INPUT")
    return value


def recovery(data, files=None):
    value = received(data, files)
    try:
        form = grammar(data)
    except discussion.DiscussionRefused:
        form = PLAIN
    return {"markdown": (value.words or value.received) if isinstance(value, UnusableEditorText) else value,
            "editor_value": value, "grammar": form}


def widget(request, value, grammar=MARKDOWN, *, rows=5, label="Text", plain_box=False):
    # Plain versions deliberately do not pass through a visual Markdown conversion.
    mode = None if grammar == PLAIN or plain_box else grammar
    decisions = ()
    if mode == MARKDOWN and isinstance(value, str) and value:
        user = getattr(request, "user", None)
        admitted = bool(getattr(user, "is_authenticated", False))
        decisions = text_display.editor_link_decisions(value, public=not admitted, credential=user if admitted else None)
    picker_url = None
    match = getattr(request, "resolver_match", None)
    if match and not plain_box:
        route = match.kwargs
        if "org" in route and "circle" in route:
            args = [route["org"], route["circle"]]
            name = "discussion_start_picker"
            if "thread" in route:
                args.append(route["thread"])
                name = "discussion_reply_picker"
            if "post" in route:
                args.append(route["post"])
                name = "discussion_edit_picker"
            picker_url = reverse(name, args=args)
    field = TextEditorField(grammar=mode, decisions=decisions, picker_url=picker_url)
    field.widget.required_message = "Enter the text of your post."
    return field.widget.render("markdown", value, attrs={
        "id": "discussion-markdown", "rows": rows, "required": True, "aria-label": label, "dir": "auto",
    })
