"""The single display of admitted Discussion words, in their own version's grammar."""
from html import unescape
import re

from django import template
from django.utils.html import linebreaks, strip_tags
from django.utils.safestring import mark_safe

from core.templatetags.f0_ui import quote_excerpt
from src.intevia.services.text_display import SIMPLE_MARKDOWN_1, render_text

register = template.Library()


def _plain(text):
    return mark_safe(linebreaks(str(text or ""), autoescape=True))


@register.simple_tag(takes_context=True)
def post_text(context, text, grammar="plain"):
    if grammar != SIMPLE_MARKDOWN_1:
        return _plain(text)
    user = getattr(context.get("request"), "user", None)
    admitted = bool(getattr(user, "is_authenticated", False))
    return render_text(str(text or ""), grammar=SIMPLE_MARKDOWN_1,
                       public=not admitted, credential=user if admitted else None,
                       glossary_available=admitted, hide_unavailable=True)


@register.simple_tag(takes_context=True)
def post_quote(context, text, grammar="plain"):
    full = post_text(context, text, grammar)
    # Cut only the admitted, visible words, never an incomplete raw link token.
    if grammar == SIMPLE_MARKDOWN_1:
        visible = unescape(strip_tags(re.sub(r"</(?:p|li|h[1-6]|blockquote)>|<br\s*/?>",
                                             " ", str(full)))).strip()
    else:
        visible = str(text or "")
    excerpt = quote_excerpt(visible)
    return {"full": full, "preview": _plain(excerpt) if excerpt else ""}
