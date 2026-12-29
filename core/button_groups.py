"""Buttons in groups (direction 244): any page with many buttons gives them here and includes one component.

    context["button_groups"] = groups(("Learn", [("Questions", url, "secondary")]), ...)
    {% include "core/components/button_groups.html" with groups=button_groups back=(label, url) only %}
"""


def groups(*given):
    # Each given group is a heading and its buttons, as (label, url, style). An empty group is left out, heading
    # included. A button that deletes leaves its group and stands last, in a group of its own with no heading. Where
    # one group remains and it has one or two buttons, a heading would say nothing more, so it has none.
    red = [button for _, buttons in given for button in buttons if button[2] == "danger"]
    shown = [(heading, [button for button in buttons if button[2] != "danger"]) for heading, buttons in given]
    shown = [{"heading": heading, "buttons": buttons} for heading, buttons in shown if buttons]
    if len(shown) == 1 and len(shown[0]["buttons"]) < 3:
        shown[0]["heading"] = ""
    return shown + ([{"heading": "", "buttons": red, "danger": True}] if red else [])
