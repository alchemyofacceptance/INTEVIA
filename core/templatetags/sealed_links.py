from django import template
from django.http import Http404
from django.urls import reverse

from core import sealed_pages

register = template.Library()


@register.simple_tag(takes_context=True)
def sealed_link(context, org, circle=None, meeting=None):
    if not sealed_pages.enabled():
        return None
    try:
        board = sealed_pages._member(context['request'], org)['board']
    except Http404:
        return None
    if circle and str(board.circle_uuid) != str(circle):
        return None
    if meeting:
        return reverse('meeting_seals', args=[org, meeting])
    return reverse('sealed_records', args=[org])


@register.simple_tag(takes_context=True)
def sealed_vote(context):
    if not sealed_pages.enabled():
        return None
    from src.intevia.services import sealed_motion
    request = context.get('request')
    match = getattr(request, 'resolver_match', None)
    if not match or not match.kwargs.get('thread'):
        return None
    scope = match.kwargs
    motion = sealed_motion.find(thread=scope['thread'])
    if motion:
        args = [scope['org'], motion.seal]
        return dict(notes=reverse('sealed_notes', args=args), read=reverse('sealed_referral', args=args),
                    trustee=sealed_pages.seals.may_read(request.user, scope['org'], scope['circle']),
                    fixed=sealed_motion.MARKER)
