"""Trustee entry from an admitted Policy or Board result. No address transcription."""
import json
from unicodedata import normalize
from urllib.parse import urlencode
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.http import require_http_methods

from core.cache import personal_response
from core.discussion_forms import issue_form, _envelope, reader_help
from core.law_pages import _unavailable, law_text_parts, split_policy_heading, policy_display_parts
from core.policy_pages import FormInput, _PRIVATE_UNCHANGED, _form_page, _one, _draft_fields, _speculative
from src.intevia.services import discussion, library_laws, policy_proposals as proposals, policy_work


def entry_url(credential, org, *, law=None, circle=None, thread=None, result=None):
    """Optional command on an existing page. Independently recheck admission on entry."""
    try:
        with transaction.atomic():
            _, board = proposals.destination(credential, org, circle=circle, thread=thread, result=result)
            if law:
                if not proposals.current_basis(board["organism_id"], law):
                    return None
                return reverse("policy_suggestion", args=(org,)) + "?" + urlencode({"policy": law["binding"]})
            return reverse("result_policy_suggestion", args=(org, circle, thread, result))
    except (discussion.DiscussionUnavailable, DatabaseError):
        return None


def law_entry_state(credential, org, law, access):
    """Show an interrupted physical head only at the detail allowed to this reader."""
    try:
        with transaction.atomic():
            actor, board = proposals.destination(credential, org)
            if proposals.current_basis(board["organism_id"], law):
                path = reverse("policy_suggestion", args=(org,))
                return {"suggest_url": path + "?" + urlencode({"policy": law["binding"]})}
            if access["head"] == law["version"]:
                return {}
            known = None
            if access["state"] == "draft":
                try:
                    receipt = policy_work.draft_receipt(credential, org, law["library_reference"], law["version_number"] + 1)
                except library_laws.LawReadUnavailable:
                    pass
                else:
                    if receipt["id"] == access["head"]:
                        known = receipt["number"]
            elif access["state"] == "published":
                from src.intevia.services import policy_adoption
                released = policy_adoption.choices(org, board["organism_id"], board["audience_at"])
                known = next((v["version_number"] for v in released if v["binding"] == law["binding"]
                              and v["version_number"] == law["version_number"] + 1), None)
            return {"revision_blocked": True, "known_successor": known}
    except (discussion.DiscussionUnavailable, DatabaseError):
        return {}


def _wording(content, fields):
    heading, _ = split_policy_heading(content)
    lines = []
    for field in fields:
        words = field["value"].replace("\r\n", "\n").replace("\r", "\n")
        if (field["required"] and not words.strip()) or "\x00" in words or any(
                key for key, _ in law_text_parts(normalize("NFC", words))):
            raise FormInput("Enter the proposed words in each labelled field. Leave out clause markers.")
        lines.append(f"[#{field['key']}] {words}" if field["key"] else words)
    return heading + "\n".join(lines)


def refusal(request, back, why, status, effect="This request recorded no Suggestion.", *, subject="Policy"):
    return render(request, "core/action_refusal.html", dict(title="The Suggestion could not be started.",
        why=why, effect=effect, action="Go back" if back else "Your organisations in INTEVIA",
        next_url=back or reverse("f0-organisation"),
        help_text=reader_help(request, None if status in (403, 503) else subject)), status=status)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def compose(request, org, circle=None, thread=None, result=None, bundle=False):
    return _form_page(request, _suggest, org, circle, thread, result, bundle)


def _suggest(request, org, circle, thread, result, bundle, *, submitted):
    back = reverse("discussion_result", args=(org, circle, thread, result)) if result else reverse("organisation_laws", args=(org,))
    if bundle:
        back = reverse("discussion_topic", args=(org, circle, thread))
    try:
        with transaction.atomic():
            return _compose(request, org, circle, thread, result, back, bundle)
    except (discussion.DiscussionUnavailable, library_laws.LawReadUnavailable):
        return _PRIVATE_UNCHANGED
    except discussion.DiscussionRefused:
        return refusal(request, back, "Reopen the form and review the current Policy.", 409)
    except proposals.ProposalRefused as exc:
        return refusal(request, back, str(exc), 409)
    except DatabaseError:
        return refusal(request, back, "The record could not be confirmed.", 503,
                       "Check the Board discussion before trying again." if submitted
                       else "This visit recorded nothing.")


def _payment_words(fields):
    return [field["value"].replace("\r\n", "\n").replace("\r", "\n") for field in fields]


def _payment_office(credential, org, circle, thread, payment):
    from src.intevia.services import care_discussion, discussion_posts

    page = discussion_posts.read_thread(credential=credential, organism_uuid=org,
                                        circle_uuid=circle, thread_uuid=thread)
    opening = page["posts"][0] if page["posts"] else None
    if (not opening or opening["hidden"] or opening["markdown"] is None
            or opening["version_uuid"] != payment["version_uuid"] or page["topic"]["title"] is None):
        return None
    pin = page["topic"].get("office_definition_uuid")
    if pin is not None:
        return pin

    # An unpinned opening can have a released observation for this exact edition.
    # A prior offer on the same Topic cannot supply the office after an edit.
    receipts = discussion._rows("""SELECT receipt FROM public.core_c500guidance
        WHERE thread_uuid=%s AND cause=%s AND kind='PAYMENT_GAP'""", [thread, opening["version_uuid"]])
    if len(receipts) != 1:
        return None
    card = care_discussion.payment_card(credential, org, thread, receipts[0]["receipt"])
    if card.get("enabled") and card.get("still_current"):
        return card.get("definition_uuid")
    return None


def _choice_evidence(credential, org, circle, thread, payment, candidates):
    from src.intevia.services import care_assistance, member_navigation, office_record

    pin = _payment_office(credential, org, circle, thread, payment) if payment else None
    if payment and pin is None:
        return {}
    try:
        directory = member_navigation.member_navigation(credential=credential, organism_uuid=org, office_pin=pin)
    except member_navigation.NavigationUnavailable:
        return {}
    offices = [directory.get("linked_office")] if payment else directory["board_offices"]
    eligible = {law["binding"]: law for law in candidates}
    matches = {}
    for office in offices:
        if not office or not office.get("label"):
            continue
        definition = office["office_definition_uuid"]
        try:
            care_assistance.read_assistance(credential=credential, organism_uuid=org,
                                            office_definition_uuid=definition)
        except care_assistance.SettingRefused:
            continue
        # The office reader resolves the recorded locator against the governing
        # version and separately checks this reader's grant to the exact adoption.
        provisions, _ = office_record._provisions(credential, org, definition)
        for row in provisions:
            law = eligible.get(row["binding"])
            if (not law or row["status"] not in ("in_force_now", "cited_and_in_force")
                    or not row["version_link"] or row["version"] != law["version_number"]
                    or row["adoption_record"] != law["act"] or row["adopting_body"] != org
                    or row["library_reference"] != law["library_reference"]):
                continue
            locator = row.get("locator")
            if not locator or locator == "payment-result":
                continue
            # Cross-check against the chooser's own released text. Never insert
            # a result address or render the office projection as raw markup.
            words = [body.strip() for key, body in law_text_parts(law["content"]) if key == locator]
            if len(words) == 1 and words[0] and normalize("NFC", words[0]) == row.get("clause"):
                matches.setdefault(law["binding"], {})[locator] = (words[0], office["label"] if payment else None)
    return {binding: next(iter(clauses.values())) for binding, clauses in matches.items() if len(clauses) == 1}


def _compose(request, org, circle, thread, result, back, bundle=False):
    actor, board = proposals.destination(request.user, org, circle=circle, thread=thread, result=result)
    circle = board["circle_uuid"]
    laws = library_laws.our_laws(credential=request.user, organism_uuid=org)["laws"]
    candidates = [law for law in laws if law["class_name"] == "POLICY" and law["issuer"] == org
                  and not law["inherited"] and proposals.current_basis(board["organism_id"], law)]
    # The Board's voting Policy is changed through its own draft, so it is not offered here (direction 830).
    from core import voting_policy_pages
    drafted = {law["binding"]: way for law in candidates if (way := voting_policy_pages.instead(request, org, law["library_reference"]))}
    candidates = [law for law in candidates if law["binding"] not in drafted]
    marks = library_laws.law_display_rows(org, candidates)
    selected = request.GET.get("policy")
    payment = None
    offer = None
    guidance = None
    if bundle:
        from src.intevia.services import bundled_ballots
        if "offer" in request.GET:
            try:
                offer = UUID(_one(request.GET, "offer"))
            except ValueError:
                raise proposals.ProposalRefused("Reopen the offer on its Topic.")
        payment = bundled_ballots.payment_preview(board, thread)
        if offer and payment:
            from src.intevia.services import care_discussion
            card = care_discussion.payment_card(request.user, org, thread, offer)
            if (not card or not card.get("enabled") or not card.get("still_current")
                    or str(card["binding_uuid"]) != selected):
                raise proposals.ProposalRefused("This offer has changed. Reopen the Topic.")
            guidance = card["sentence"]
        elif offer and request.method == "POST" and _one(request.POST, "action") == "submit":
            # An exact replay may reach the form after formation has consumed the live preview.
            reviewed = _envelope(request, _one(request.POST, "review"), "suggest_policy", org, selected, result)
            prior = discussion._rows("""SELECT b.payment_opening AS version_uuid,d.markdown
                FROM public.core_c500bundle b JOIN public.core_discbody d ON d.version_uuid=b.payment_opening
                JOIN public.core_heldpolicyproposal h ON h.request_uuid=b.policy_signature
                WHERE b.thread_uuid=%s AND b.policy_signature=%s AND b.care_offer=%s AND h.author_id=%s""",
                [thread, reviewed["request"], offer, actor.pk])
            payment = prior[0] if prior else None
        if not payment:
            raise proposals.ProposalRefused("This payment has changed or has already gone forward. Reopen its Topic.")
    alternative = thread if thread and not result and not bundle else None
    if alternative:
        source = proposals.topic_instrument(request.user, org, circle, alternative)
        if not source:
            raise discussion.DiscussionUnavailable()
        selected = str(source["binding_id"])
        back = reverse("discussion_topic", args=(org, circle, alternative))
    way = next((way for binding, way in drafted.items() if str(binding) == selected), None)
    if way:
        if way["drafts"] and request.method != "POST":
            return redirect(way["url"])
        return render(request, "core/action_refusal.html", dict(title="This Policy is changed through its own draft.", why=" ".join(way["lines"]),
            effect="This request recorded no Suggestion.", action=way["label"], next_url=way["url"], help_text=reader_help(request, "Policy")), status=409)
    paper = next((law for law in candidates if str(law["binding"]) == selected), None)
    ctx = dict(bundle=bundle, payment=payment, back=back, catalogue_domains=True, chooser=request.path)
    if result:
        from src.intevia.services import cq_reads
        origin = cq_reads.result_post(credential=request.user, organism_uuid=org, circle_uuid=circle,
            thread_uuid=thread, result_uuid=result, governance_only=True, detail=True)
        ctx["origin"] = origin["wording"]
    if payment and payment.get("post_uuid") and (paper or not selected):
        from core.discussion_edit import payment_edit_link
        ctx["payment_edit"] = payment_edit_link(request, org, circle, thread, payment["post_uuid"],
                                                paper["binding"] if paper else None, offer)
    ctx["guidance"] = guidance
    if paper is None:
        if request.method == "POST" or selected:
            return refusal(request, back, "This Policy is no longer available for this revision.", 409)
        evidence = _choice_evidence(request.user, org, circle, thread, payment, candidates) if candidates else {}
        choices = []
        for mark in marks:
            binding = mark["binding"]
            clause, office = evidence.get(binding, (None, None))
            choices.append(dict(title=mark["title"], version_number=mark["version_number"],
                                url=request.path + "?" + urlencode({"policy": binding}), clause=clause, office=office))
        if payment:
            choices.sort(key=lambda choice: not choice["office"])
        return render(request, "core/policy_suggestion.html", dict(ctx, choices=choices, library_org=org))
    mark = next(m for m in marks if m["binding"] == paper["binding"])
    access = policy_work.revision_access(request.user, org, paper, "In force now")
    if not access:
        raise discussion.DiscussionUnavailable()
    roster = sorted(set(access["author_ids"]) | {actor.pk})
    authors = policy_work.contributor_rows(roster, access["author_ids"], actor.pk)
    request._draft_revision = str(paper["version"])
    snap = dict(head=paper["version"], authors=roster, epoch=actor.access_epoch, result=str(result or ""),
                thread=str(thread or ""), circle=str(circle))
    if payment:
        snap["payment_opening"] = str(payment["version_uuid"])
    if offer:
        snap["offer"] = str(offer)
    post = request.method == "POST"
    _, body = split_policy_heading(paper["content"])
    fields = _draft_fields(body, request.POST if post else None)
    title = _one(request.POST, "title") if post and not bundle else ("Revise " + mark["title"])[:90]
    if bundle:
        title = mark["title"]
    ctx.update(alternative=alternative, selected=mark, fields=fields, number=paper["version_number"], title=title,
        parts=policy_display_parts(request.user, org, paper["content"]), authors=authors,
        declaration=proposals.DECLARATION, law_url=reverse("organisation_law_version",
        args=(org, paper["binding"], paper["version_number"])))
    if post:
        if _speculative(request):
            return refusal(request, back, "A preview cannot submit this form.", 400)
        token = _one(request.POST, "review")
        action = _one(request.POST, "action")
        payment_reply = action in ("keep_payment", "discard_payment")
        if payment_reply:
            prompt = _envelope(request, token, "edit_payment", org, paper["binding"], thread)
            token = prompt["confirmation"]["review"]
        env = _envelope(request, token, "suggest_policy", org, paper["binding"], result)
        if env.get("confirmation") != snap:
            return refusal(request, back, "The Policy or its contributor list changed. Review it again.", 409)
        ctx["review"] = token
        if payment_reply or action == "edit_payment":
            if not bundle or not payment or not payment.get("post_uuid"):
                raise discussion.DiscussionUnavailable()
            if any(len(request.POST.getlist(field["name"])) != 1 for field in fields):
                raise discussion.DiscussionRefused(code="form")
            if action != "keep_payment":
                if not ctx.get("payment_edit"):
                    raise discussion.DiscussionUnavailable()
                words = _payment_words(fields)
                changed = words != _payment_words(_draft_fields(body)) and any(word.strip() for word in words)
                stamp = salted_hmac("core.payment-edit.words", json.dumps(words), algorithm="sha256").hexdigest()
                if not changed or (payment_reply and prompt["confirmation"]["stamp"] == stamp):
                    response = redirect(ctx["payment_edit"])
                    response.status_code = 303
                    return response
                ctx["confirm_payment"] = True
                ctx["review"] = issue_form(request, "edit_payment", org, paper["binding"], thread=thread,
                                           confirmation={"review": token, "stamp": stamp})
        elif action == "choose":
            ctx["confirm_discard"] = True
        elif action == "discard":
            return redirect(request.path)
        elif action == "submit":
            try:
                if not title.strip() or len(title) > 90:
                    raise FormInput("Give the Suggestion a title of up to 90 characters.")
                proposed = _wording(paper["content"], fields)
                if proposed == _wording(paper["content"], _draft_fields(body)):
                    raise FormInput("Change the wording before starting a Policy revision.")
                if _one(request.POST, "affirm") != "yes":
                    raise FormInput("Confirm the declaration for the wording shown here.")
                signature = dict(credential=request.user, organism_uuid=org, circle_uuid=circle,
                    binding=paper["binding"], head=snap["head"], text_basis=snap["head"],
                    origin_kind="LIVE_PAYMENT" if bundle else ("RESULT" if result else "POLICY"),
                    origin_thread=thread if bundle or result else None, origin_result=result,
                    request_uuid=UUID(env["request"]), wording=proposed, author_ids=roster, affirm=True)
                if bundle:
                    created = bundled_ballots.form(payment_opening=payment["version_uuid"], offer=offer, **signature)
                else:
                    created = proposals.start_revision(title=title, alternative_to=alternative, **signature)
                response = redirect("discussion_topic", org, circle, created)
                response._draft_saved = True
                response.status_code = 303
                return response
            except FormInput as exc:
                ctx["error"] = str(exc)
                ctx["help_text"] = reader_help(request, "Policy")
        elif action != "keep":
            return refusal(request, back, "Reopen this form to continue.", 400)
    else:
        ctx["review"] = issue_form(request, "suggest_policy", org, paper["binding"], thread=result, confirmation=snap)
    if not ctx.get("error"):
        ctx["library_org"] = org
    return render(request, "core/policy_suggestion.html", ctx, status=400 if ctx.get("error") else 200)


@personal_response
@login_required(login_url="login")
@require_http_methods(["POST"])
def withdraw(request, org, circle, thread):
    back = reverse("discussion_topic", args=(org, circle, thread))
    try:
        env = _envelope(request, _one(request.POST, "review"), "withdraw_policy", org, circle, thread)
        if _speculative(request):
            return refusal(request, back, "A preview cannot withdraw a Suggestion.", 400, "Nothing was withdrawn.")
        proposals.withdraw_revision(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread,
                                    request_uuid=UUID(env["request"]))
    except (discussion.DiscussionUnavailable, discussion.DiscussionRefused):
        return _unavailable(request, refused_submission=True)
    except proposals.ProposalRefused as exc:
        return refusal(request, back, str(exc), 409, "Nothing was withdrawn.")
    except DatabaseError:
        return refusal(request, back, "The withdrawal could not be confirmed.", 503, "Check the Topic before trying again.")
    response = redirect(back)
    response.status_code = 303
    return response
