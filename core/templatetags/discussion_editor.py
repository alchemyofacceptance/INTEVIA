from django import template

from core import discussion_editor

register = template.Library()


@register.simple_tag(takes_context=True)
def author_field(context, value, grammar, rows, label, plain_box=False):
    return discussion_editor.widget(context.get("request"), value, grammar,
                                    rows=rows, label=label, plain_box=plain_box)
