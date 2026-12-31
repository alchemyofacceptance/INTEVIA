from django.db import transaction
from django.utils.crypto import salted_hmac
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from core import discussion_edit, discussion_forms, library_document_picker as links
from core.cache import personal_response
from src.intevia.services import discussion, member_navigation


def _author(request, org, circle, thread, post):
    if post:
        context = {}
        target, state = discussion_edit._target(request, org, circle, thread, post, context)
        if discussion_edit._gate(context, target, state) or discussion_edit._kind(context, target) == "wording":
            raise discussion.DiscussionUnavailable()
    elif thread:
        _, context = discussion_forms._read_page(request.user, org, circle, thread)
        if discussion_forms.reply_gate(context):
            raise discussion.DiscussionUnavailable()
    else:
        listing = discussion_forms._board_listing(request.user, org, circle)
        if not any(row["can_start_topic"] for row in listing["categories"]):
            raise discussion.DiscussionUnavailable()


@personal_response
@csrf_protect
@require_POST
def picker(request, org, circle, thread=None, post=None):
    fields = request.POST
    if len(fields.getlist("intent")) != 1 or any(key in fields for key in ("action", "publish", "accept", "operation_uuid", "preview")):
        return links.reads.unavailable_response(request)
    try:
        with transaction.atomic():
            actor, _, _, _ = member_navigation._admitted_scope(request.user, org)
            _author(request, org, circle, thread, post)
            receipt = salted_hmac("discussion.picker", f"{org}.{circle}.{thread}.{post}.{actor.identity_id}.{actor.access_epoch}",
                                  algorithm="sha256").hexdigest()
            response = links._choose(fields, dict(credential=request.user, organism_uuid=org, public=False,
                                                  glossary_available=True), receipt)
            _author(request, org, circle, thread, post)
            return response
    except (*links.PICKER_REFUSALS, PermissionError):
        return links.reads.unavailable_response(request)
