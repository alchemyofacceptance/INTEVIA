"""Founder & Steward and nominated/current Privacy Coordinator's own page."""
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.shortcuts import render, redirect
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models, privacy_office as office, service_projects, support
from core.cache import personal_response

TITLE = "INTEVIA Privacy Coordinator"
# What each press did, said once. The office's own page then shows how it stands.
DONE = {
    "PROPOSE": "You named the next INTEVIA Privacy Coordinator. They have been asked to accept.",
    "ACCEPT": "You accepted. You are now the INTEVIA Privacy Coordinator.",
    "DECLINE": "You declined the appointment. The current holder keeps the office.",
    "TAKE_BACK": "You took back the office.",
    "WITHDRAW": "You withdrew the nomination. You keep the office.",
    "RESIGN": "You resigned from this office. It is with the Founder & Steward again.",
}
NO_HOLDER = "There is no qualified holder of the Privacy Coordinator's office now."
NO_FOUNDER = "There is no qualified Founder & Steward to take the office back."
SALT = "intevia.privacy-office-501.v1"


def visible(me, seen):
    return bool(me is not None and seen and me.pk in (
        seen["founder_identity"], seen["holder_identity"], seen["nominee_identity"]))


def standing(me):
    # What the Support page says about this office to somebody whom it concerns, or nothing.
    seen = office.snapshot()
    if not visible(me, seen):
        return {}
    if me.pk == seen["nominee_identity"]:
        line, label, variant = "You have been asked to take this office.", "Read and answer", "primary"
    elif me.pk == seen["holder_identity"]:
        line, label, variant = "You hold this office.", "Open the office", "secondary"
    else:
        line, label, variant = "You are the Founder & Steward. Somebody else holds this office.", "Open the office", "secondary"
    return {"privacy_office_url": reverse("privacy_office"), "privacy_office_line": line,
            "privacy_office_label": label, "privacy_office_variant": variant}


def envelope(me, seen, operation):
    """An exact page is signed for this actor, access epoch, office, proposal and operation."""
    return signing.Signer(salt=SALT).sign_object({
        "actor": me.pk, "epoch": me.access_epoch, "key": str(uuid4()),
        "root": seen["root_id"], "holder": seen["holder"], "head": seen["head"],
        "revision": str(seen["revision"]) if seen["revision"] else None,
        "proposal": str(seen["proposal"]) if seen["proposal"] else None, "operation": operation,
        # The founder who holds the office withdraws a nomination. Anyone else's holder gives the office back.
        "withdraws": seen["holder_identity"] == me.pk,
    })


def decode(me, token):
    """A copied or modified envelope cannot be used by a different person."""
    if me is None:
        raise support.Refused(office.CHANGED)
    try:
        said = signing.Signer(salt=SALT).unsign_object(token)
        if said["actor"] != me.pk or said["epoch"] != me.access_epoch:
            raise support.Refused(office.CHANGED)
        return said
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        raise support.Refused(office.CHANGED)


def page_context(me, seen, refusal=""):
    """Render the current appointment and the actions that this person can take."""
    crumbs = [("You", reverse("f0-you")), ("Your requests to Support", reverse("support_requests"))]
    context = {"crumbs": crumbs, "up_url": reverse("support_requests"), "refusal": refusal,
               "heading": TITLE}
    if not visible(me, seen):
        return context
    names = service_projects.names((seen["holder_identity"], seen["founder_identity"], seen["nominee_identity"]))
    context.update({"show_office": True, "holder": names.get(seen["holder_identity"]) or (NO_HOLDER if not seen["holder_identity"] else "Member"),
                    "nominee": names.get(seen["nominee_identity"]) or ("Member" if seen["nominee_identity"] else ""),
                    "vacancy": NO_FOUNDER if not seen["founder_identity"] else "",
                    "holder_is_me": seen["holder_identity"] == me.pk})
    if seen["holder"] is None:
        return context
    if context["holder_is_me"]:
        circle = support.root_circle(support.PRIVACY_HOME)
        if circle is not None:
            context["requests_url"] = reverse("support_team", args=[seen["organism_id"], circle.circle_uuid])
    founder = me.pk == seen["founder_identity"]
    if founder and not seen["proposal"]:
        members = list(models.OrganismMembership.objects.filter(
            living_organism_id=seen["root_id"], state="ACTIVE", identity__access_state="active"
        ).exclude(identity_id__in=[seen["holder_identity"], seen["founder_identity"]])
            .values("pk", "identity_id"))
        named = service_projects.names(row["identity_id"] for row in members)
        context["members"] = sorted(
            [{"id": row["pk"], "name": named.get(row["identity_id"]) or "Member"} for row in members],
            key=lambda row: (row["name"].casefold(), row["id"]))
        context["propose"] = envelope(me, seen, "PROPOSE")
    if founder and (seen["holder_identity"] != me.pk or seen["proposal"]):
        context["take_back"] = envelope(me, seen, "TAKE_BACK")
        context["cancel_only"] = seen["holder_identity"] == me.pk
    if seen["proposal"] and me.pk == seen["nominee_identity"]:
        if seen["founder_identity"]:
            context["accept"] = envelope(me, seen, "ACCEPT")
        context["decline"] = envelope(me, seen, "DECLINE")
    if seen["holder_identity"] == me.pk and not founder and seen["founder_identity"]:
        context["resign"] = envelope(me, seen, "RESIGN")
    return context


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def appointment(request):
    me = request.intevia_identity
    seen = office.snapshot()
    refusal = ""
    if request.method == "POST":
        try:
            said = decode(me, request.POST.get("press", ""))
            if not seen or said["root"] != seen["root_id"]:
                raise support.Refused(office.CHANGED)
            office.command(me, said["operation"], key=said["key"], holder=said["holder"], head=said["head"],
                           revision=said["revision"], proposal=said["proposal"], epoch=said["epoch"],
                           nominee=request.POST.get("nominee") if said["operation"] == "PROPOSE" else None)
        except support.Refused as exc:
            refusal = str(exc)
        else:
            # The page is opened afresh, so a reload repeats neither the press nor its words. A departing holder or
            # declining nominee may no longer read the office, and reads the words on their requests to Support.
            did = said["operation"]
            if did == "TAKE_BACK" and said.get("withdraws"):
                did = "WITHDRAW"
            messages.success(request, DONE[did])
            return redirect("privacy_office" if visible(me, office.snapshot()) else "support_requests")
        return render(request, "core/privacy_office.html",
                      page_context(me, office.snapshot(), refusal=refusal), status=409)
    if not visible(me, seen):
        return render(request, "core/organisation_unavailable.html", status=404)
    return render(request, "core/privacy_office.html", page_context(me, seen))
