"""The pages of a flag about a law (direction 197, box 5): the member's press, and Support's one page."""
from uuid import uuid4

from django import forms
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import law_flag, models, support
from core.cache import personal_response
from core.support_pages import within_limit


def _missing(request):
    """Answer 404 with the page for what is unavailable."""
    return render(request, "core/organisation_unavailable.html", status=404)


def offer(identity, org, binding, version_number):
    """The address of the flag's page, for a member reading a law they may flag. None otherwise. The law's own page
    stands without it."""
    try:
        owner = models.LivingOrganism.objects.filter(organism_id=org).first()
        if owner is None or law_flag.may_flag(identity, owner, binding, version_number) is None:
            return None
        return reverse("law_flag", args=[org, binding, version_number])
    except Exception:
        return None


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def flag(request, org, binding, version_number):
    """The member's press: "Send this law's words to INTEVIA with my flag"."""
    me = request.intevia_identity
    owner = models.LivingOrganism.objects.filter(organism_id=org).first()
    found = law_flag.may_flag(me, owner, binding, version_number) if owner is not None else None
    if found is None:
        return _missing(request)
    refusal, words = "", ""
    if request.method == "POST":
        words = request.POST.get("words", "")
        try:
            key = forms.UUIDField().clean(request.POST.get("key", ""))
            within_limit(request, me, key)
            made = law_flag.flag(me, owner, binding, version_number, key=key, words=words)
            return HttpResponseRedirect(reverse("support_request", args=[made.request_uuid]) + "?flagged=1")
        except forms.ValidationError:
            refusal = "This could not be sent. Nothing was sent. Open the page again and try once more."
        except support.Refused as said_no:
            refusal = str(said_no)
    from core import support_look
    back = reverse("organisation_law_version", args=[org, binding, version_number])
    name = law_flag.name_of(found)
    organisation = support_look.organisation_name(owner)
    return render(request, "core/law_flag.html", {
        "library_org": org, "organisation_name": organisation, "law_name": name, "version": version_number,
        "refusal": refusal, "words": words, "key": uuid4(), "action": reverse("law_flag", args=[org, binding, version_number]),
        "back_url": back, "crumbs": [(organisation, reverse("organisation_home", args=[org])),
                                     ("Organisation laws", reverse("organisation_laws", args=[org]))]},
        status=400 if refusal else 200)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def team_law(request, org, circle, request_uuid):
    """Support's one page of a flag: the facts of the one law flagged, in the version flagged. Nothing else of the
    organisation, and not who flagged. Reading it is recorded in the same act."""
    from core import support_look, support_pages
    me, found = request.intevia_identity, support_pages._team(request, org, circle)
    one = support.one_for_team(me, found, request_uuid) if found is not None else None
    if one is None or law_flag.of(one) is None:
        return _missing(request)
    back = reverse("support_team_request", args=[org, circle, request_uuid])
    try:
        known, law, _ = law_flag.read(me, one)
    except support.Refused as said_no:
        return render(request, "core/law_flag_team.html", {"library_org": org, "refusal": str(said_no), "back_url": back,
                                                           "number": one.number, "crumbs": []}, status=403)
    name = support.team_name(found)
    return render(request, "core/law_flag_team.html", {
        "library_org": org, "number": one.number, "organisation_name": support_look.organisation_name(known.living_organism),
        "law_name": known.law_name, "version": known.version_number, "law": law, "flagged_at": known.at,
        "paragraphs": [line for line in (law["content"] or "").splitlines() if line.strip()], "back_url": back,
        "crumbs": [("INTEVIA", reverse("organisation_home", args=[org])), (name, reverse("circle_page", args=[org, circle])),
                   (support.HEADINGS[name], reverse("support_team", args=[org, circle]))]})
