import re
from html.parser import HTMLParser

from django import template

from src.intevia.services.text_display import SIMPLE_MARKDOWN_1, render_text

register = template.Library()


class _Visible(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.words = []

    def handle_data(self, data):
        self.words.append(data)

    def handle_endtag(self, tag):
        if tag in {'p', 'li', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote'}:
            self.words.append(' ')


def _normal(value):
    return ' '.join(value.split())


@register.filter
def law_formatted(value, heading_level=2):
    source = str(value).replace('\r\n', '\n').replace('\r', '\n')
    # A link can deliberately change its visible label or be refused by the reader.
    # Preserve its literal wording here rather than guessing at equivalence.
    if '[' in source or '\\' in source or '\ufeff' in source:
        return value
    # A star inside a sum, and a sign before an amount, are words of the law. "> 50%" is not a quotation.
    if re.search(r'\w\*{1,2}[^\s*][^*\n]*\*', source) or re.search(r'^\s*>\s*[\d£$€=+.-]', source, re.M):
        return value
    heading_level = int(heading_level)
    lines = source.split('\n')
    headings = [len(m.group(1)) for line in lines if (m := re.match(r'^(#{1,6})\s+\S', line))]
    floor = min(headings, default=1)
    drawing = []
    expected = []
    marked = False
    last_heading = heading_level - 1
    for line in lines:
        if line.strip() == '>':
            drawing.append('')
            expected.append('')
            marked = True
            continue
        match = re.match(r'^(#{1,6}|-|>) (\S.*)$', line)
        words = line
        if match:
            marker, words = match.groups()
            marked = True
            if marker.startswith('#'):
                level = min(len(marker) - floor + heading_level, last_heading + 1, 6)
                last_heading = level
                drawing.append('#' * (level - 1) + ' ' + words)
            else:
                drawing.append(line)
        else:
            drawing.append(line)
        # Remove only paired, nonempty emphasis marks; any other star remains.
        without = re.sub(r'(?<!\*)\*\*([^*\n]+?)\*\*(?!\*)', r'\1', words)
        without = re.sub(r'(?<!\*)\*([^*\n]+?)\*(?!\*)', r'\1', without)
        marked |= without != words
        expected.append(without)
    if not marked:
        return value
    rendered = render_text('\n'.join(drawing), grammar=SIMPLE_MARKDOWN_1)
    visible = _Visible()
    visible.feed(str(rendered))
    actual = _normal(''.join(visible.words)).replace('• ', '')
    if actual != _normal('\n'.join(expected)):
        return value
    return rendered
