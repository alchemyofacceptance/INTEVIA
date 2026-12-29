from django import template
from src.intevia.services.clock import database_now

register = template.Library()


@register.simple_tag
def law_path_rows(adoption, earlier, version, *, as_of=None, publication=None, ending_result=None):
    adoption = adoption or {}
    now = as_of or database_now()
    rows = []

    def add(kind, at, **fields):
        ahead = bool(at and at > now)
        rows.append(dict(kind=kind, at=at, ahead=ahead, **fields))

    start = adoption.get('in_force_from')
    add('force', start, version=version)
    recorded = adoption.get('recorded')
    if recorded and recorded != start:
        add('recorded', recorded)
    end = adoption.get('end_at')
    if end:
        add('end', end, result_address=ending_result)
    if publication and publication.get('at'):
        add('publication', publication['at'], publication=publication)
    for law in earlier or []:
        add('earlier', law.get('end_at') or law.get('in_force_from'), law=law)
    rows.sort(key=lambda row: (row['at'] is not None, row['at']), reverse=True)
    return rows
