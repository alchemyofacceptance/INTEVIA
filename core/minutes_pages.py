from datetime import date

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core import meeting_rules, minutes, models
from core.cache import personal_response
from src.intevia.services import discussion
from src.intevia.services.clock import database_now


class Dates(forms.Form):
    start = forms.DateField(label="From", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    end = forms.DateField(label="To", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))

    def clean(self):
        data = super().clean()
        start, end = data.get("start"), data.get("end")
        if start and end and end < start:
            self.add_error("end", "Choose a day on or after the first date.")
        elif start and end and (end - start).days > minutes.LONGEST:
            self.add_error("end", "Choose dates no more than three years apart.")
        return data


def may_open(organisation, person):
    # Trustees first (direction 736). A member's reading of the same page is a proposal in the return, not built.
    try:
        board, rights = meeting_rules.board_for(organisation, person)
    except (meeting_rules.Refused, models.Circle.DoesNotExist):
        return None
    return board if rights["trustee"] else None


def link(user, org):
    organisation = models.LivingOrganism.objects.get(organism_id=org)
    person = models.Identity.objects.get(credential=user)
    return reverse("board_minutes", args=[org]) if may_open(organisation, person) else None


@personal_response
@login_required(login_url="login")
@require_safe
@transaction.atomic
def page(request, org):
    organisation = get_object_or_404(models.LivingOrganism, organism_id=org)
    person = get_object_or_404(models.Identity, credential=request.user)
    board = may_open(organisation, person)
    if board is None:
        raise Http404
    today = database_now().date()
    start, end = minutes.first_dates(today)
    asked = "start" in request.GET or "end" in request.GET
    form = Dates(request.GET if asked else None, initial=dict(start=start, end=end), label_suffix="")
    if asked and form.is_valid():
        start, end = form.cleaned_data["start"], form.cleaned_data["end"]
    shown = None if asked and not form.is_valid() else minutes.read(request.user, organisation, board, start, end)
    from core import support_look
    name = support_look.organisation_name(organisation)
    return render(request, "core/minutes.html", dict(
        organisation=organisation, library_org=org, form=form, shown=shown, name=name,
        board_url=reverse("circle_page", args=[org, board.circle_uuid]),
        heading=f"{name}: the Board, {minutes.day(start)} to {minutes.day(end)}",
        taken=minutes.day(today)), status=200 if shown is not None else 400)
