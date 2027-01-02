"""Public Library pages; root platform switch is only for its Founder Steward."""
from django.db import Error, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from core.cache import personal_response
from src.intevia.services import library_public as public


def unavailable(request):
    return render(request, "core/library_unavailable.html", {"hide_membership_navigation": True}, status=404)


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def switch(request, org):
    try:
        if request.method == "POST":
            public.change_switch(request, org, request.POST.get("predecessor"), request.POST.get("choice"))
            return redirect("library_public_switch", org=org)
        home, position, latest = public.switch_state(request, org)
    except (public.Refused, Error):
        return unavailable(request)
    return render(request, "core/library_public_switch.html",
                  {"library_org": home.organism_id, "position": position, "latest": latest})


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def request_page(request, org, key, number):
    from src.intevia.services.text_display import render_document
    try:
        if request.method == "POST":
            action = request.POST.get("action")
            if action == "send":
                public.send_request(request, org, key, number, request.POST.get("digest"),
                                    [request.POST.get(f"declare{i}") for i in range(1, 4)])
            elif action == "make_public":
                public.root_signoff(request, org, key, number, request.POST.get("digest"),
                                    [request.POST.get(f"declare{i}") for i in range(1, 4)])
            else:
                try:
                    record_id = int(request.POST.get("record", ""))
                except (ValueError, TypeError):
                    raise public.Refused() from None
                public.request_action(request, org, key, number, action, record_id)
            return redirect("library_public_request", org=org, key=key, number=number)
        document = public.document_at(org, key)
        context = public.request_context(request, document, number)
    except (public.Refused, Error, public.models.LivingOrganism.DoesNotExist):
        return unavailable(request)
    context["body"] = render_document(context["document"], credential=request.user)
    return render(request, "core/library_public_request.html", context)


def review(request, activity):
    from core import library_public_service, service_projects, service_plan
    from src.intevia.services.text_display import render_document
    refusal = False
    try:
        if request.method == "POST":
            try:
                library_public_service.act(request, activity)
            except (public.Refused, service_projects.Refused):
                refusal = True
            else:
                return redirect(request.path)
        context = library_public_service.review_context(activity, request.intevia_identity)
    except (public.Refused, Error):
        return unavailable(request)
    context["refusal"] = refusal
    context["activity_days"] = service_plan.activity_days(activity, service_plan.zone_for(activity.project))
    context["activity_found"] = (service_projects.template_for(activity.project).found(activity)
                                 if activity.status == service_projects.ActivityStatus.COMPLETE else ())
    if context["edition"]:
        context["body"] = render_document(context["edition"] | {"audience": "Public"})
    return render(request, "core/library_public_review.html", context, status=409 if refusal else 200)


@personal_response
@require_http_methods(["GET", "HEAD"])
def visitor_list(request):
    try:
        with transaction.atomic():
            public.lock_homes(public.root())
            return _visitor_list_locked(request)
    except (public.Refused, Error):
        return unavailable(request)


def _visitor_list_locked(request):
    from django.core.paginator import Paginator
    try:
        if not public.enabled():
            return unavailable(request)
        latest = {}
        for row in public.visitor_rows():
            old = latest.get(row["document_key"])
            if old is None or row["version_number"] > old["version_number"]:
                latest[row["document_key"]] = row
        rows = sorted(latest.values(), key=lambda row: (row["title"].casefold(), row["version_number"]))
    except (public.Refused, Error):
        return unavailable(request)
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    return render(request, "core/library_public_list.html",
                  {"page": page, "hide_membership_navigation": True})


@personal_response
@require_http_methods(["GET", "HEAD"])
def visitor_document(request, key, number):
    try:
        with transaction.atomic():
            public.lock_homes(public.root())
            row = next(public.visitor_rows(key=key, number=number, for_page=True), None)
            if row is None:
                return render(request, "core/library_document_off_list.html",
                              {"hide_membership_navigation": True}, status=404)
            return public_document_response(request, row)
    except (public.Refused, Error):
        return unavailable(request)


def public_document_response(request, row):
    """Count an admitted opening only after the visitor page renders."""
    from core.ui_views import is_prefetch
    from src.intevia.services import library_document_reads as reads
    from src.intevia.services.text_display import render_document

    # Only the versions that a visitor can open are named. The page's own is one of them.
    with transaction.atomic():
        shown = {one["version_id"] for one in public.visitor_rows(key=row["document_key"])}
        path = reads.path_rows(reads.edition_rows(shown), row["version_number"],
                               lambda number: reverse("library_public_document", args=[row["document_key"], number]))
    response = render(request, "core/library_public_document.html",
                      {"document": row, "path": path, "body": render_document(row, title=row["title"]), "hide_membership_navigation": True})
    if request.method == "GET" and not is_prefetch(request):
        reads.count_completed_view(row["document_key"])
    return response


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def visitor_report(request, key, number):
    from django import forms
    from core.accounts.common import limited

    class ReportForm(forms.Form):
        reason = forms.CharField(max_length=4000)
        reply = forms.EmailField(required=False, max_length=254)

    form = ReportForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        if limited(request, "library_public_report"):
            return render(request, "core/library_public_report.html", {"limited": True,
                          "hide_membership_navigation": True}, status=429)
        try:
            public.send_report(key, number, form.cleaned_data["reason"], form.cleaned_data["reply"])
        except (public.Refused, Error):
            # A report on an unknown address cannot reveal whether the edition
            # was ever public. A storage error, however, cannot claim receipt.
            return unavailable(request)
        return render(request, "core/library_public_report.html", {"received": True,
                      "hide_membership_navigation": True})
    try:
        if public.report_target(key, number) is None:
            return unavailable(request)
    except (public.Refused, Error):
        return unavailable(request)
    return render(request, "core/library_public_report.html", {"form": form,
                  "hide_membership_navigation": True})


@personal_response
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def hold(request, report_id):
    try:
        public.privacy_actor(request)
        report = public.models.LibraryPublicReport.objects.filter(pk=report_id).first()
        if report is None:
            return unavailable(request)
        if request.method == "POST":
            if request.POST.get("confirm") != "yes":
                return unavailable(request)
            public.privacy_hold(request, report_id)
            return redirect("library_public_hold", report_id=report_id)
    except (public.Refused, Error):
        return unavailable(request)
    held = public.privacy_held(report.release.version_id)
    return render(request, "core/library_public_hold.html", {"report": report, "held": held})
