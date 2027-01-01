from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

from core.cache import personal_response
from src.intevia.services import information_requests, library_document_reads as reads


def _person(request):
    person = getattr(request, "intevia_identity", None)
    return person if person and person.credential_id == request.user.pk else None


@personal_response
@login_required
@csrf_protect
@require_http_methods(["GET", "HEAD", "POST"])
def ask(request, document_key):
    person = _person(request)
    row = reads.read_document(credential=request.user, document_key=document_key, for_page=True) if person else None
    asking = information_requests.asking(document_key, person.pk) if row and not row.get("off_list") and row["member"] else None
    if asking is None:
        return reads.unavailable_response(request)
    page = redirect("library_document", document_key=document_key)
    if asking["state"] != "ask":  # The document's page says why.
        return page
    note, refusal = request.POST.get("note", ""), None
    if request.method == "POST":
        try:
            information_requests.ask(credential=request.user, document_key=document_key, note=note)
        except information_requests.Refused as error:
            refusal = str(error) or information_requests.REFUSED
        else:
            messages.success(request, f"{asking['author']} is asked. The answer comes to your Home.")
            return page
    return render(request, "core/library_document_hand_over.html", {
        "document": row, "library_org": row["organisation_uuid"], "asking": asking, "note": note, "refusal": refusal,
        "longest": information_requests.NOTE}, status=400 if refusal else 200)


@personal_response
@login_required
@csrf_protect
@require_POST
def answer(request, key):
    back = redirect(reverse("f0-you") + "?tab=service" if request.POST.get("from") == "service" else reverse("shell"))
    choice = request.POST.get("answer")
    if choice not in ("agree", "keep") or _person(request) is None:
        return back
    try:
        done = information_requests.answer(credential=request.user, key=key, agree=choice == "agree")
    except information_requests.Refused as error:
        messages.warning(request, str(error) or information_requests.GONE)
        return back
    messages.success(request, f"The organisation looks after “{done['title']}” now." if choice == "agree"
                     else f"You keep “{done['title']}”. Nobody can ask again for 30 days.")
    return back
