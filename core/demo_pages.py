from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from core import demonstration as demo, models
from core.cache import personal_response


@personal_response
@login_required(login_url="login")
@require_POST
def seat(request, org):
    owner = get_object_or_404(models.LivingOrganism, organism_id=org)
    person = request.intevia_identity
    state = demo.panel(owner, person)
    if not state or state["over"]:
        raise Http404
    if not state["ready"]:
        try:
            demo.seat_all(owner, person)
        except Exception:
            messages.warning(request, "Some seats could not be confirmed. Check the Board and try again.")
        else:
            messages.success(request, "The made-up trustees have taken their seats.")
    return redirect("organisation_home", org=org)


@personal_response
@login_required(login_url="login")
def close(request, org):
    from django.shortcuts import render
    from django.http import HttpResponseNotAllowed
    from core.founding.conceive import _scope
    from django.core import signing
    owner=get_object_or_404(models.LivingOrganism,organism_id=org)
    founder=request.intevia_identity
    if demo.room(owner.pk)!=(founder.pk,None):
        raise Http404
    binding=[_scope(request),str(org)]
    salt="demo.close"
    if request.method in ("GET","HEAD"):
        return render(request,"core/demo_close.html",dict(org=org,command=signing.dumps(binding,salt=salt)))
    if request.method!="POST":
        return HttpResponseNotAllowed(["GET","HEAD","POST"])
    try:
        if request.POST.get("understood")!="on" or signing.loads(
                request.POST.get("command",""),salt=salt,max_age=3600)!=binding:
            raise Http404
    except signing.BadSignature:
        raise Http404
    close_room(org,owner,founder)
    messages.success(request,"Your demonstration organisation is closed. Its record stays.")
    return redirect("founding-four-paths")


def close_room(org, owner, founder):
    from django.db import connection, transaction
    with transaction.atomic(),connection.cursor() as cur:
        cur.execute("SELECT s015_lock_organisms(ARRAY[%s]::uuid[])",[org])
        cur.execute("""UPDATE demo_room SET closed=intevia_clock_statement()
                     WHERE org=%s AND founder=%s AND closed IS NULL""",[owner.pk,founder.pk])
        if cur.rowcount!=1:
            raise Http404
