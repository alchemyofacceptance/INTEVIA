"""The session stays with the founder. Each command has a single represented subject."""
from uuid import UUID, uuid4, uuid5

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import connection
from django.http import Http404
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from core import demonstration as demo, discussion_forms, discussion_pages, models
from core.cache import personal_response
from core.founding.conceive import _scope
from core.ui import ballot_choice_labels
from src.intevia.services import cq, discussion, discussion_posts, election_pages, elections

SALT = "demonstration.board.v1"
WORDS = {"CONFIRM":"confirmed the wording", "QUESTION":"asked a question", "ANSWER":"voted",
         "CONFLICT":"declared a conflict", "ELECT_SECOND":"seconded a nomination",
         "ELECT_CONSENT":"accepted the nomination"}


def actions(person, org, circle, thread):
    scope = dict(credential=person.credential, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
    vote = cq.board_topic_vote(**scope)
    if not vote or vote.get("own_conflict"):
        return []
    options = []
    if vote.get("phase") == "CLARITY":
        for op, label in (("CONFIRM","I am clear"), ("QUESTION","Ask a question")):
            if vote.get(op.lower()+"_version") and not (op == "CONFIRM" and vote.get("own_clear")):
                options.append((op,label,str(vote["clarity_version"]),str(vote["clarity_window"])))
        if "CONFLICT" in vote.get("clarity_actions",()):
            options.append(("CONFLICT","Declare a conflict","",str(vote["clarity_window"])))
    if vote.get("election") and vote.get("phase") in ("PREPARATION","VOTING"):
        record = election_pages.nominations(**scope)
        if not record:
            return options
        if vote["phase"]=="PREPARATION":
            from core.election_pages import nominating, _state, leaves_alone
            if nominating(record) and record["plan"].get("type") == "OFFICE":
                for row in record["rows"]:
                    if (row["person"] == record["reader"] and _state(row) == "waiting"
                            and not leaves_alone(row)):
                        options.append(("ELECT_CONSENT", "Accept the nomination", str(row["nomination"]), ""))
            if record["plan"].get("second") and nominating(record) and record.get("on_body",True):
                for row in record["rows"]:
                    if not row["withdrawn"] and not row.get("seconded_by") and record["reader"] not in (
                            row["person"],row.get("nominator")):
                        options.append(("ELECT_SECOND","Second "+row["name"],str(row["nomination"]),""))
        else:
            ballot = election_pages.ballot(**scope)
            if ballot and ballot.get("may_vote"):
                names = {str(row["person"]):row["name"] for row in record["rows"]}
                candidates = [str(row["person"]) for row in ballot["slate"]]
                choices = [(key,names[key]) for key in candidates]
                if len(candidates)==1:
                    choices = [("QUALIFIED","For "+names[candidates[0]]),
                               ("NOT_QUALIFIED","Against "+names[candidates[0]])]
                if ballot.get("abstention"):
                    choices.append(("ABSTAIN","Abstain"))
                options.extend(("ANSWER",label,choice,str(ballot["ballot"])) for choice,label in choices)
    elif vote.get("phase")=="VOTING" and (ballot:=vote.get("ballot")) and ballot.get("may_answer"):
        if vote["read_at"] < vote["deadline"]:
            options.extend(("ANSWER",ballot_choice_labels()[choice],choice,str(ballot["ballot_uuid"]))
                           for choice in ballot["options"])
    return options


def target(request, org, circle, thread):
    owner = models.LivingOrganism.objects.filter(organism_id=org,founder_identity=request.intevia_identity).first()
    if not owner or demo.room(owner.pk)!=(request.intevia_identity.pk,None):
        return None
    if not models.Circle.objects.filter(parent_organism=owner,circle_uuid=circle,kind="GOVERNANCE").exists():
        return None
    from src.intevia.services import sealed_motion
    if sealed_motion.find(thread=thread):
        return None
    return owner


def blocks(request, org, circle, thread):
    owner = target(request,org,circle,thread)
    if owner is None:
        return []
    with connection.cursor() as cur:
        cur.execute("SELECT person,op FROM demo_press WHERE org=%s AND thread=%s ORDER BY at,k",[owner.pk,thread])
        history = cur.fetchall()
    result = []
    for person in demo.subjects(owner.pk):
        controls=[]
        for op,label,value,window in actions(person,org,circle,thread):
            body = [_scope(request),str(org),str(circle),str(thread),person.pk,op,value,window,str(uuid4())]
            controls.append(dict(op=op,label=label,token=signing.dumps(body,salt=SALT)))
        result.append(dict(person=person.display_name,controls=controls,
                           acts=[WORDS[op] for pk,op in history if pk==person.pk]))
    return result


@personal_response
@login_required(login_url="login")
@require_POST
def press(request, org, circle, thread):
    owner = target(request,org,circle,thread)
    if owner is None or len(request.POST.getlist("press"))!=1:
        raise Http404
    try:
        data = signing.loads(request.POST["press"],salt=SALT,max_age=3600)
        if data[:4]!=[_scope(request),str(org),str(circle),str(thread)]:
            raise Http404
        pk,op,value,window,nonce = data[4:]
        key = UUID(nonce)
        person = next(p for p in demo.subjects(owner.pk) if p.pk==pk)
    except (signing.BadSignature,ValueError,StopIteration):
        raise Http404
    try:
        if op == "ELECT_CONSENT":
            # The native office service must enter at top level. Its locked check
            # writes the paired receipt before the election accepts the nomination.
            from types import SimpleNamespace
            from core import election_pages as pages
            scope = dict(credential=person.credential, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
            record = election_pages.nominations(**scope)
            if (op, value, window) not in [(a,v,w) for a,_,v,w in actions(person,org,circle,thread)]:
                raise ValueError
            def paired():
                _, context = discussion_pages._read_page(request.user,org,circle,thread)
                if context["posts"][0]["hidden"] or context["topic"]["topic_type"] != "SUGGESTION":
                    raise Http404
                demo.attribute(request.intevia_identity, person, owner.pk,
                               discussion._board_id(org,circle), thread, key, op)
            confirmation = dict(nomination=value, answer="waiting", buttons=["accept"])
            pages._answer(SimpleNamespace(user=person.credential), scope, key, record,
                          dict(confirmation=confirmation), True, before_consent=paired)
        else:
            _other_press(request, org, circle, thread, owner, person, key, op, value, window)
    except Http404:
        raise
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Demonstration press refused. %s",type(exc).__name__)
        messages.warning(request,"This answer could not be confirmed. Check the current wording, rules and answers.")
    else:
        messages.success(request,f"You answered for {person.display_name}.")
    return redirect("discussion_topic",org,circle,thread)


def _other_press(request, org, circle, thread, owner, person, key, op, value, window):
    with cq.command_atomic():
        cq._lock(key,org)
        _, context = discussion_pages._read_page(request.user,org,circle,thread)
        if context["posts"][0]["hidden"] or context["topic"]["topic_type"]!="SUGGESTION":
            raise Http404
        if not any((a,v,w)==(op,value,window) for a,_,v,w in actions(person,org,circle,thread)):
            raise ValueError
        board = discussion._board_id(org,circle)
        demo.attribute(request.intevia_identity,person,owner.pk,board,thread,key,op)
        args = dict(credential=person.credential, organism_uuid=org,circle_uuid=circle,thread_uuid=thread,
                    request_uuid=key)
        if op=="CONFIRM":
            cq.confirm_clarity(**args,version_uuid=UUID(value))
        elif op=="CONFLICT":
            cq.declare_conflict(**args,basis=discussion_forms._one(request.POST,"basis").strip())
        elif op=="QUESTION":
            words = discussion_forms._one(request.POST,"markdown").strip()
            if not words or discussion_forms.reply_gate(context):
                raise ValueError
            cq.raise_clarity_question(**args,version_uuid=UUID(value))
            discussion_posts.reply(**(args | {"request_uuid":uuid5(key,"clarity-question-reply")}),
                post_uuid=uuid4(),markdown=words,category_uuid=context["category"]["category_uuid"])
        elif op=="ANSWER":
            cq.answer(**args,ballot_uuid=UUID(window),choice=value if value in cq.BALLOT_OPTIONS else UUID(value))
        elif op=="ELECT_SECOND":
            elections.second(**args,nomination_uuid=UUID(value))
        else:
            raise ValueError
