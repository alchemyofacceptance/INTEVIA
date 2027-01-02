from django import template
from core import demonstration, models

register = template.Library()


@register.simple_tag(takes_context=True)
def demo_panel(context, org):
    owner = models.LivingOrganism.objects.get(organism_id=org)
    return demonstration.panel(owner, context["request"].intevia_identity)


@register.simple_tag(takes_context=True)
def demo_answers(context, org, circle, thread):
    from core.demo_votes import blocks
    return blocks(context["request"], org, circle, thread)


@register.simple_tag(takes_context=True)
def demo_invitation(context):
    from core.demo_learning import invitation
    return invitation(context["request"])


@register.simple_tag(takes_context=True)
def demo_timing(context, org, circle, thread):
    from core.demo_wait import panel
    return panel(context["request"], org, circle, thread)


@register.simple_tag(takes_context=True)
def demo_result(context):
    request = context["request"]
    if not getattr(request, "demonstration_key", None):
        return
    from django.db import connection
    from core import demo_votes, demo_wait
    args = request.resolver_match.kwargs
    thread = args["thread"]
    owner = demo_votes.target(request, args["org"], args["circle"], thread)
    if not owner:
        return
    with connection.cursor() as cur:
        cur.execute("""SELECT w.called,w.nominations,w.notice FROM demo_wait w
            JOIN core_cqact a ON a.act_uuid=%s AND a.thread_uuid=w.thread
            WHERE w.org=%s AND w.thread=%s AND w.at<=a.recorded_at ORDER BY w.at""",
            [args["result"], owner.pk, thread])
        history = [demo_wait.terms(*row) for row in cur.fetchall()]
        cur.execute("""SELECT i.display_name,s.display_name,p.op FROM demo_press p
            JOIN core_identity i ON i.id=p.principal JOIN core_identity s ON s.id=p.person
            JOIN core_cqact a ON a.act_uuid=%s AND a.thread_uuid=p.thread
            WHERE p.org=%s AND p.thread=%s AND p.at<=a.recorded_at ORDER BY p.at,p.k""",
            [args["result"], owner.pk, thread])
        acts = [(who, demo_votes.WORDS[op], subject) for who, subject, op in cur.fetchall()]
    return dict(history=history, acts=acts)


@register.simple_tag(takes_context=True)
def preparation_days(context):
    request = context["request"]
    if not getattr(request, "demonstration_key", None):
        return
    from django.db import connection
    args = request.resolver_match.kwargs
    with connection.cursor() as cur:
        cur.execute("""SELECT round(extract(epoch FROM ((a.facts->>'due')::timestamptz-i.effective_at))/86400)
           FROM core_cqact a JOIN core_livingorganism l ON l.id=a.organism_id
           JOIN LATERAL (SELECT * FROM core_cqact c WHERE c.thread_uuid=a.thread_uuid
             AND c.operation='INITIATE' AND c.ordinal<a.ordinal ORDER BY c.ordinal DESC LIMIT 1) i ON true
           WHERE l.organism_id=%s AND a.thread_uuid=%s AND a.operation='PREPARED'
             AND i.request#>>'{attachment,kind}' IS NULL AND a.effective_at<(a.facts->>'due')::timestamptz
             AND (%s::uuid IS NULL OR a.ordinal<(SELECT ordinal FROM core_cqact WHERE act_uuid=%s))
           ORDER BY a.ordinal DESC LIMIT 1""",
           [args["org"], args["thread"], args.get("result"), args.get("result")])
        row = cur.fetchone()
        return int(row[0]) if row else None
