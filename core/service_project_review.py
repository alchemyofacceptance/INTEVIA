"""The Board's review of an imported constitution: a Service Project template (direction 135, box R1).

One person typed, or checked, INTEVIA's copy of the constitution. Here the Board checks that copy against
the original document, one article at a time, and its Chair leads. The review starts when the Board has a
Chair, however the Chair came to hold the office: the database's own reader of the Chair is asked, and it
does not ask how. Only trustees see the review. A Board that has already confirmed its constitution by
"Ask the Board to confirm" gets no review (ruling WC5).

A trustee checks an article on its activity's page: INTEVIA's copy beside the way to the original file,
"Copied wrongly" on any clause with the right words, and a tick to say the original was looked at. A clause
the founder left out of the copy has an activity too: the Board checks that leaving it out was right
(direction 138). What is typed is plain data until the Chair sends the review to the Board (ruling WC1).
"""
import re

from datetime import datetime
from uuid import uuid5

from django import forms
from django.db import DatabaseError, IntegrityError, transaction
from django.urls import reverse

from core import board_confirmation, models, service_projects
from core.founding import constitution_import, constitution_words
from src.intevia.services import discussion

NOT_LOOKED = "Tick the box to say you have looked at the original document yourself."
NO_RIGHT_WORDS = ("Type the right words for {label}, as your document has them. "
                  "If the copy is right after all, press \"This clause is right after all\".")
NO_ANSWER = "Say whether leaving this out was right."
NO_REASON = "Say in a few words why it should not have been left out."
_NUMBERED = re.compile(r"\(?(\d+(?:\.\d+)+|\d+|[a-z]|[ivxlc]+)[.)]?\s")


def quoted(words):
    """Someone's own words in quotation marks, closing the sentence: a full stop is added only where they have none."""
    words = words.strip()
    return f"“{words}”" + ("" if words.endswith((".", "!", "?")) else ".")


def article_of(activity):
    return models.ConstitutionClause.objects.filter(pk=activity.about_id).select_related("reading__file").first()


def clauses(article):
    """The clauses of one article as (key, label, words): its lines, or its sentences when it is one line."""
    found, _ = constitution_import._parts(article.words)
    rows = []
    for position, words in enumerate(found, start=1):
        numbered = _NUMBERED.match(words.lstrip())
        label = f"clause {numbered[1]}" if numbered and "." in numbered[1] else f"part {position} of {len(found)}"
        rows.append((str(position), label, words))
    return rows


class ArticleForm(forms.Form):
    """One article checked: which clauses were copied wrongly, their right words, and the tick.

    No script is needed. "Copied wrongly" and "This clause is right after all" are buttons that save the
    form with one clause opened or closed, so the page comes back as the person left it.
    """

    looked = forms.BooleanField(required=False)

    def __init__(self, data=None, *, article, answers):
        super().__init__(data)
        self.article = article
        self.left_out = bool(article.left_out_note)
        kept = (answers or {}).get("clauses") or {}
        said = lambda name, otherwise="": (data.get(name, otherwise) if data is not None else otherwise)
        self.rows, self.result = [], {"looked": False, "clauses": {}}
        mark = said("mark")
        for key, label, words in clauses(article):
            wrong = (said("wrong_" + key) == "1") if data is not None else key in kept
            if mark == "wrong:" + key:
                wrong = True
            elif mark == "right:" + key:
                wrong = False
            right = said("right_" + key, (kept.get(key) or {}).get("right", words)).replace("\r\n", "\n").strip()
            self.rows.append({"key": key, "label": label, "words": words, "wrong": wrong, "right": right or words})
            if wrong:
                self.result["clauses"][key] = {"label": label, "entered": words, "right": right}
        self.result["looked"] = (said("looked") == "on") if data is not None else bool((answers or {}).get("looked"))
        if self.left_out:
            self.result["left_out_right"] = ({"yes": True, "no": False}.get(said("left_out_right")) if data is not None
                                             else (answers or {}).get("left_out_right"))
            self.result["reason"] = said("reason", (answers or {}).get("reason", "")).strip()

    def clean(self):
        if not self.result["looked"]:
            self.add_error(None, NOT_LOOKED)
        for found in self.result["clauses"].values():
            if not found["right"] or found["right"] == found["entered"].strip():
                self.add_error(None, NO_RIGHT_WORDS.format(label=found["label"]))
        if self.left_out:
            if self.result["left_out_right"] is None:
                self.add_error(None, NO_ANSWER)
            elif self.result["left_out_right"] is False and not self.result["reason"]:
                self.add_error(None, NO_REASON)
        return self.cleaned_data


WAITS_FOR_A_CHAIR = "The review of your constitution starts when your Board has a Chair."
ABOUT = "constitution-clause"


def chair(circle):
    """The identity id of the person who is the Board's Chair now, or None.

    public.cmt_board_chair is main's reader: one Chair whose office is in effect now. It reads the
    office's own record, so a Chair elected in INTEVIA and a Chair recorded as holding the office from
    before INTEVIA are found the same way, with no second rule here.
    """
    rows = discussion._rows("""
        SELECT m.identity_id FROM public.core_contextualroleassignment a
          JOIN public.core_organismmembership m ON m.id=a.membership_id
         WHERE a.id=public.cmt_board_chair(%s, public.intevia_clock_statement(), public.intevia_clock_statement())""",
                            [circle.parent_organism_id])
    return rows[0]["identity_id"] if rows else None


def trustee(circle, identity):
    """Whether this person has a place on the Board now."""
    return service_projects.has_place(circle, identity)


def _copy(circle):
    """The approved copy whose words are on the record as the organisation's constitution, or None."""
    if circle.kind != "GOVERNANCE":
        return None
    organisation = models.LivingOrganism.objects.filter(pk=circle.parent_organism_id).first()
    copy = organisation and constitution_import.approved(organisation)
    if copy is None:
        return None
    binding = str(constitution_words.names(organisation.organism_id)["binding"])
    if not discussion._rows("SELECT 1 FROM public.core_organismlawbinding WHERE binding_uuid=%s", [binding]):
        return None
    # Ruling WC5: where the Board has already confirmed this entry by its simpler vote, there is nothing to review.
    entered = next((row for row in board_confirmation.documents(organisation.organism_id)
                    if binding in (row.get("bindings") or [str(row["binding"])])), None)
    if entered is not None:
        asking = board_confirmation._asked_in(entered, board_confirmation.askings(organisation.organism_id),
                                              board_confirmation.lists(organisation.organism_id))
        if asking is not None and asking["result"] and asking["result"]["carried"]:
            return None
    return copy


class ConstitutionReview(service_projects.Template):
    key = "constitution-review"
    version = 1
    label = "Review of the constitution"
    count_title = "Articles checked"
    left_word = "to check"
    activity_word = "article"
    # The Board's vote closes the review, not the last article (ruling WC1).
    closes_itself = False

    def due(self, circle):
        copy = _copy(circle)
        if copy is None or chair(circle) is None:
            return None
        # A clause left out of the copy has an activity too: the Board checks that leaving it out was right.
        articles = copy.clauses.order_by("position")
        return service_projects.Start(
            name="Review the imported constitution", subject=f"constitution-import:{copy.pk}", leader_office="CHAIR",
            description="\n".join((
                "Your constitution was brought into INTEVIA from a file.",
                "So far only one person has checked INTEVIA's copy against that file.",
                "Here the Board checks the copy against the original document, one article at a time.",
                "When every article is checked, the Board confirms the whole in one vote.")),
            activities=tuple(service_projects.Step(
                title=(f"Article {article.number}: {article.heading}" if article.heading else f"Article {article.number}")
                + (" (left out of the copy)" if article.left_out_note else ""),
                about_kind=ABOUT, about_id=article.pk) for article in articles))

    def waiting(self, circle):
        return WAITS_FOR_A_CHAIR if _copy(circle) is not None and chair(circle) is None else ""

    def tells(self, circle, identity):
        return trustee(circle, identity)

    def may_see(self, project, identity):
        return trustee(project.circle, identity)

    def may_work(self, activity, identity):
        return trustee(activity.project.circle, identity)

    def leader(self, project):
        person = chair(project.circle)
        return models.Identity.objects.filter(pk=person).first() if person else None

    def leader_words(self, project):
        return "Chair" if chair(project.circle) else "the Chair, when the Board has one"

    form_template = "core/components/review_article.html"

    def form(self, activity, data=None):
        article = article_of(activity)
        return ArticleForm(data, article=article, answers=activity.answers) if article is not None else None

    def answers(self, activity, form):
        return form.result

    def form_context(self, activity, form):
        article, organisation = form.article, activity.project.living_organism
        return {"article": article, "rows": form.rows, "result": form.result, "file_name": article.reading.file.name,
                "original_url": reverse("constitution_document", args=[organisation.organism_id]),
                "name": f"Article {article.number}", "errors": form.non_field_errors() if form.is_bound else ()}

    def found(self, activity):
        answers = activity.answers or {}
        if "left_out_right" in answers:
            if answers["left_out_right"]:
                return ("Leaving it out was right",)
            return ("It should not have been left out: " + answers.get("reason", ""),)
        wrong = len(answers.get("clauses") or {})
        if not wrong:
            return ("The copy is right",)
        return (f"{wrong} clause{'' if wrong == 1 else 's'} copied wrongly",
                *(f"{found['label'].capitalize()}. Entered as {quoted(found['entered'])} The document says {quoted(found['right'])}"
                  for found in answers["clauses"].values()))

    def may_reopen(self, activity, identity):
        # Once the review is with the Board, or confirmed, its articles stand as they were sent.
        asked = latest(activity.project)
        if asked is not None and (asked["result"] is None or asked["result"]["carried"]):
            return False
        return service_projects.leads(activity.project, identity)

    def settle(self, project):
        self.settle_from(project, latest(project))

    def settle_from(self, project, asked):
        if asked and asked["result"] and asked["result"]["carried"]:
            models.ServiceProject.objects.filter(pk=project.pk).exclude(status=service_projects.Status.COMPLETE).update(
                status=service_projects.Status.COMPLETE, ended_at=_stamp(asked["result"]["at"]),
                completed_how=models.ServiceProject.CompletedBy.VOTE)
            project.refresh_from_db()

    def instructions(self, project):
        from core import outside_meeting
        return self.instructions_from(project, outside_meeting.meeting_only(project.living_organism.organism_id))

    def instructions_from(self, project, meeting_only):
        words = super().instructions(project)
        if meeting_only:
            return words.replace("When every article is checked, the Board confirms the whole in one vote.",
                                 "Checking the articles does not itself confirm the copy.")
        return words

    def status_words(self, project):
        return self.status_from(latest(project))

    def status_from(self, asked, *, notice=None):
        if asked is None:
            return ""
        if (board_confirmation.meeting_notice(asked) if notice is None else notice):
            return "No vote can open in Discussion" if asked["result"] is None else "No vote opened"
        if asked["result"] is None:
            return "With the Board for its vote"
        if asked["result"].get("altered"):
            return "Not confirmed: the vote's words were changed"
        if asked["result"].get("stopped"):
            return "Not confirmed: the question ended with no vote"
        return "Confirmed by the Board" if asked["result"]["carried"] else "The Board did not confirm this"

    def closing(self, project, identity):
        from core import outside_meeting
        asked, (done, every) = latest(project), service_projects.count(project)
        meeting_only = outside_meeting.meeting_only(project.living_organism.organism_id)
        said = {"heading": "The Board's vote", "lines": []}
        if asked is not None:
            notice = board_confirmation.meeting_notice(asked)
            said.update(link_url=_vote_url(project, asked),
                        link_label="See the question" if notice else "See the Board's vote")
            if notice:
                said["heading"] = "The Board's decision"
            if asked["result"] is None:
                said["lines"] = [notice or "The review is with the Board for its vote."]
                return said
            if asked["result"]["carried"]:
                said["lines"] = [f"The Board confirmed the constitution as checked on {_day(asked['result']['at'])}.",
                                 *confirmed_lines(project)]
                return said
            said["lines"] = [*(ALTERED if asked["result"].get("altered") else
                                 (board_confirmation.ended_words(asked["result"]),)),
                             "The copy stands as it was entered.",
                             *(() if meeting_only else
                               ("The Chair can reopen any article that was disputed, and then ask the Board again.",))]
        if meeting_only:
            said["heading"] = "The Board's decision"
            # The articles can still be checked. The vote that would close the review cannot open (direction 513).
            said["lines"].append(outside_meeting.MEETING_ONLY)
            return said
        if identity is not None and getattr(identity, "credential", None) is not None:
            # A corrected clause that sets one of the Board's own voting rules: what the vote would put right,
            # read from the right words and shown before anything is sent (direction 162, core/corrected_rules.py).
            from core import corrected_rules
            said["lines"] += corrected_rules.proposal(project, identity.credential)["lines"]
        left = every - done
        said["lines"].append(f"The Chair can send the review to the Board now that all {every} articles are checked."
                             if not left else f"The Chair can send the review to the Board when all {every} articles are "
                                              f"checked. {left} {'is' if left == 1 else 'are'} still to check.")
        if service_projects.leads(project, identity):
            said.update(button="Send to the Board", not_ready=bool(left))
        return said

    def send(self, project, credential, identity):
        from core import corrected_rules, policy_add
        from src.intevia.services import cq, discussion_posts, member_navigation
        organisation = project.living_organism.organism_id
        board = policy_add.board_place(credential, organisation)
        if board is None:
            raise service_projects.Refused("The Board's discussion is not open to you. Nothing was recorded.")
        try:
            with transaction.atomic():
                # Sending and reopening take turns (direction 153): each locks the project's row, then looks.
                service_projects.lock(project)
                asked, (done, every) = latest(project), service_projects.count(project)
                if (not service_projects.leads(project, identity) or done != every or not every
                        or (asked is not None and (asked["result"] is None or asked["result"]["carried"]))):
                    raise service_projects.Refused("This cannot be sent to the Board now. Nothing was recorded.")
                number = len(askings(project)) + 1
                thread = _thread(project, number)
                rules = corrected_rules.proposal(project, credential)
                corrected_rules.record_sending(project, thread, rules["attachment"])
                # Main is asked only now, with the note kept: before it, main always says no (direction 182).
                corrected_rules.permitted(project, rules["attachment"])
                scope = dict(credential=credential, organism_uuid=organisation, circle_uuid=board[0], thread_uuid=thread)
                topic = discussion_posts.start_topic(
                    **scope, category_uuid=board[1], post_uuid=uuid5(thread, "post"), request_uuid=uuid5(thread, "topic"),
                    title=VOTE_TITLE, markdown=vote_words(project, rules["lines"]), topic_type="SUGGESTION")
                # The corrected rule rides with this one vote, as main's own settings change (migration 0207).
                cq.put_forward(**scope, version_uuid=topic["version"], request_uuid=uuid5(thread, "vote"),
                               **({"attachment": rules["attachment"]} if rules["attachment"] else {}))
        except corrected_rules.MainRefused as refused:
            # Leaving the block undid the note, the Topic and the vote together. The Chair is told why: the
            # page shows a refusal marked `say` in its own words (core/service_pages.py).
            told = service_projects.Refused(str(refused))
            told.say = True
            raise told from refused
        except (IntegrityError, DatabaseError, discussion.DiscussionRefused, cq.CQRefused,
                member_navigation.NavigationUnavailable) as refused:
            raise service_projects.Refused("We could not put this to the Board. Nothing was recorded.") from refused
        return reverse("discussion_topic", args=(organisation, board[0], thread)) + "#vote"

    def measures(self, project):
        wrong = sum(len((answers or {}).get("clauses") or {})
                    for answers in project.activities.values_list("answers", flat=True))
        from core import outside_meeting
        note = ("The Board's decision covers every correction together."
                if outside_meeting.meeting_only(project.living_organism.organism_id) else
                "The Board votes on every correction, in its one closing vote")
        return ({"title": "Clauses marked Copied wrongly", "value": str(wrong), "tone": "pending", "note": note},)


# The closing vote (box R3). Each asking is its own Topic in the Board's discussion, found again by its number,
# as core/board_confirmation.py does. No table is kept: the Topic, which cannot be edited, and its vote are
# the record of the review (ruling WC1).

VOTE_TITLE = "Confirm our constitution as the Board has checked it"
# Direction 153: said wherever a vote that was not on the words INTEVIA sent would otherwise read as a confirmation.
ALTERED = (board_confirmation.OTHER_WORDS,
           "The words of the vote were changed after the review was sent.")
# Ruling WF1 (direction 144): "The members did confirm the original document. The Board is confirming the copying."
# The vote confirms INTEVIA's copy, with its corrections. It makes no new version of the constitution.
COPY_ONLY = ("The members agreed the constitution itself. The Board is confirming that INTEVIA's copy of it is right.",
             "This vote makes no new version of the constitution.")


def confirmed_lines(project):
    """After a carried vote: what was confirmed, in one or two sentences, each its own paragraph."""
    wrong, missing = len(corrections(project)), len(wrongly_left_out(project))
    if not wrong and not missing:
        return ("INTEVIA's copy says what the document says.",)
    said = []
    if wrong:
        said.append(f"{wrong} clause{' was' if wrong == 1 else 's were'} copied wrongly, and the Board has confirmed the right words.")
    if missing:
        said.append(f"{missing} clause{' was' if missing == 1 else 's were'} left out of the copy and should not have been, "
                    f"and the Board has confirmed {'its' if missing == 1 else 'their'} words.")
    return (*said, "The constitution's page shows each clause as recorded, and then its right words.", COPY_ONLY[1])


def how_agreed(project):
    """Who agreed the constitution, when and by which resolution, as its own record has it, or ""."""
    organisation = project.living_organism.organism_id
    binding = str(constitution_words.names(organisation)["binding"])
    entered = next((row for row in board_confirmation.documents(organisation)
                    if binding in (row.get("bindings") or [str(row["binding"])])), None)
    if entered is None:
        return ""
    from src.intevia.services import library_policy
    own = library_policy.recorded_as_own(entered["version"], _organisation_name(project))
    return own["facts"] if own else ""


def _organisation_name(project):
    from src.intevia.services import _record_names
    from src.intevia.services.clock import database_now
    with transaction.atomic():
        return _record_names.full_name_and_short_label(owner_id=project.living_organism_id, cut=database_now())[0]


def _thread(project, number):
    from src.intevia.services import discussion_posts
    return discussion_posts.review_vote_thread(project.project_uuid, number)


def _stamp(value):
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _day(value):
    stamp = _stamp(value)
    return f"{stamp.day} {stamp:%B %Y}"


def askings(project):
    """Each time the Board was asked to confirm this review, oldest first, with how its vote ended if it has."""
    return board_confirmation.every_round(lambda number: _thread(project, number))


def list_details(projects):
    if not projects:
        return {}
    owners = sorted({p.living_organism_id for p in projects})
    chairs = {row["owner"]: row["identity_id"] for row in discussion._rows("""
        SELECT owner, m.identity_id FROM unnest(%s::bigint[]) AS owners(owner)
        JOIN public.core_contextualroleassignment a
          ON a.id=public.cmt_board_chair(owner, public.intevia_clock_statement(), public.intevia_clock_statement())
        JOIN public.core_organismmembership m ON m.id=a.membership_id
        """, [owners])}
    rules = {row.living_organism_id: row.rule["answer"] == "NO" for row in
             models.VotingRuleCheck.objects.filter(living_organism_id__in=owners, body="BOARD", line="outside")
             .order_by("living_organism_id", "-pk").distinct("living_organism_id")}
    unresolved = list(projects)
    latest_by_project = {}
    size = 16
    while unresolved:
        by_thread = {str(_thread(project, n)): project.pk for project in unresolved for n in range(1, size + 1)}
        rounds = {project.pk: [] for project in unresolved}
        for row in board_confirmation.rounds_of([_thread(project, n) for project in unresolved for n in range(1, size + 1)]):
            rounds[by_thread[str(row["thread"])]].append(row)
        again = []
        for project in unresolved:
            found = rounds[project.pk]
            if len(found) == size:
                again.append(project)
            else:
                latest_by_project[project.pk] = found[-1] if found else None
        unresolved = again
        size *= 2
    from core import outside_meeting
    pending = [row["thread"] for row in latest_by_project.values() if row and row["result"] is None]
    notices = outside_meeting.question_notices(pending)
    def notice(row):
        if row is None:
            return ""
        if row["result"] is None:
            return notices.get(str(row["thread"]), "")
        return board_confirmation.meeting_notice(row)
    return {p.pk: (chairs.get(p.living_organism_id), latest_by_project[p.pk],
                   rules.get(p.living_organism_id, False), notice(latest_by_project[p.pk])) for p in projects}


def latest(project):
    rows = askings(project)
    return rows[-1] if rows else None


def _vote_url(project, asked):
    return reverse("discussion_topic", args=(project.living_organism.organism_id, project.circle.circle_uuid,
                                             asked["thread"])) + "#vote"


def corrections(project):
    """Every clause marked Copied wrongly, in the articles' order: (article's title, who checked it, the correction)."""
    rows = list(project.activities.all())
    shown = service_projects.names([row.completed_by_id for row in rows])
    return [(row.title, shown.get(row.completed_by_id, "a member"), found)
            for row in rows for found in ((row.answers or {}).get("clauses") or {}).values()]


def wrongly_left_out(project):
    """Every clause a reviewer said should not have been left out: (article's title, who checked it, the clause, why)."""
    rows = [row for row in project.activities.all() if (row.answers or {}).get("left_out_right") is False]
    shown = service_projects.names([row.completed_by_id for row in rows])
    clauses_ = models.ConstitutionClause.objects.in_bulk([row.about_id for row in rows])
    return [(row.title, shown.get(row.completed_by_id, "a member"), clauses_[row.about_id], row.answers.get("reason", ""))
            for row in rows if row.about_id in clauses_]


def _same_words(text):
    return " ".join(text.split())


def _put_to_the_vote(thread):
    """The words INTEVIA sent to the Board in this Topic, with every run of spaces and lines as one space."""
    rows = discussion._rows("""SELECT b.markdown FROM public.core_discpost p
        JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid AND v.version_number=1
        JOIN public.core_discbody b ON b.version_uuid=v.version_uuid
        WHERE p.thread_uuid=%s AND p.post_number=1""", [thread])
    return _same_words(rows[0]["markdown"]) if rows else ""


def vote_words(project, rules=()):
    """The Topic's words, written from the review: every correction in full, and who checked each article.

    `rules` are the lines about a corrected voting rule, as the page showed them before sending.
    """
    rows = list(project.activities.all())
    shown = service_projects.names([row.completed_by_id for row in rows])
    wrong, missing = corrections(project), wrongly_left_out(project)
    count = len(wrong) + len(missing)
    lines = ["The Board has checked INTEVIA's copy of our constitution against the original document, article by article.",
             "", f"{len(rows)} article{'' if len(rows) == 1 else 's'} {'was' if len(rows) == 1 else 'were'} checked. "
             + (f"{len(wrong)} clause{' was' if len(wrong) == 1 else 's were'} copied wrongly, and "
                f"{'is' if len(wrong) == 1 else 'are'} put right below." if wrong else
                "" if missing else "No clause was found copied wrongly.")
             # Direction 213: a clause left out that should not have been is said, and its own words are voted on.
             + (f"{' ' if wrong else ''}{len(missing)} clause{' was' if len(missing) == 1 else 's were'} left out of the copy "
                f"and should not have been, and {'its words are' if len(missing) == 1 else 'their words are'} below."
                if missing else ""),
             ""]
    for title, who, found in wrong:
        lines += [f"- {title}, {found['label']}, checked by {who}. Entered as {quoted(found['entered'])} "
                  f"The document says {quoted(found['right'])}"]
    for title, who, clause, reason in missing:
        lines += [f"- {title}, checked by {who}. The note when it was left out: {quoted(clause.left_out_note)} "
                  f"Why it should not have been: {quoted(reason)} The document says {quoted(clause.words)}"]
    lines += ["", "Who checked each article:", ""]
    for row in rows:
        answers = row.answers or {}
        if "left_out_right" in answers:
            said = ("Leaving it out was right." if answers["left_out_right"]
                    else "It should not have been left out: " + answers.get("reason", ""))
        else:
            wrong_here = len(answers.get("clauses") or {})
            said = "The copy is right." if not wrong_here else f"{wrong_here} clause{'' if wrong_here == 1 else 's'} copied wrongly."
        lines.append(f"- {row.title}: {shown.get(row.completed_by_id, 'a member')}. {said}")
    agreed = how_agreed(project)
    if rules:
        lines += ["", "How the Board's votes are counted:", "", *(f"- {line}" for line in rules)]
    lines += ["", *([agreed, ""] if agreed else []), COPY_ONLY[0], "",
              (f"A vote in favour confirms the copy with {'this correction' if count == 1 else 'these corrections'}. "
               if count else "A vote in favour confirms that the copy says what the document says. ") + COPY_ONLY[1]]
    return "\n".join(lines)


def _not_confirmed(asked):
    return ALTERED[0] if asked["result"].get("altered") else board_confirmation.ended_words(asked["result"])


def law_page(organisation_uuid, binding, identity):
    """What the constitution's own page says about the review, or None. Trustees alone are told of a review in progress."""
    if str(binding) != str(constitution_words.names(organisation_uuid)["binding"]):
        return None
    project = models.ServiceProject.objects.filter(
        living_organism__organism_id=organisation_uuid, template_key=ConstitutionReview.key).select_related(
        "circle", "living_organism").order_by("-pk").first()
    if project is None:
        return None
    asked = latest(project)
    notice = board_confirmation.meeting_notice(asked)
    if asked is None or (asked["result"] and not asked["result"]["carried"]):
        if not trustee(project.circle, identity):
            return {"line": _not_confirmed(asked), "url": _vote_url(project, asked),
                    "link": "See the question" if notice else "See the Board's vote", "replaces": True} if asked else None
        done, every = service_projects.count(project)
        return {"line": (_not_confirmed(asked) + " " if asked else "")
                        + f"The Board is checking this copy against the original document. {done} of {every} articles checked.",
                "url": reverse("service_project", args=[organisation_uuid, project.circle.circle_uuid, project.project_uuid]),
                "link": "See the review", "replaces": bool(asked)}
    if asked["result"] is None:
        line = "The Board has checked this copy article by article, and has been asked to confirm it."
        if notice:
            line += " " + notice
    else:
        line = (f"Confirmed by the Board on {_day(asked['result']['at'])}, after checking it article by article."
                # On the constitution's own page the sentence that points to this page is left out.
                + " " + " ".join(line for line in confirmed_lines(project) if not line.startswith("The constitution's page")))
    return {"line": line, "url": _vote_url(project, asked),
            "link": "See the question" if notice else "See the Board's vote", "replaces": True,
            "right": right_words(organisation_uuid) if asked["result"] else None}


def right_words(organisation_uuid):
    """The right words the Board has confirmed, for any page that shows the copy's clauses, or None.

    Nothing is given until the review's vote has carried. `by_clause` pairs each article's mark on the
    constitution's page with its corrections. `left_out` holds each clause wrongly left out of the copy, with
    the mark of the article it follows (None when it comes first), so that it is shown in its place.
    The recorded law is not touched: both wordings are shown, the recorded one first (ruling WF1).
    """
    project = models.ServiceProject.objects.filter(
        living_organism__organism_id=organisation_uuid, template_key=ConstitutionReview.key).select_related(
        "circle", "living_organism").order_by("-pk").first()
    asked = project and latest(project)
    if not asked or not asked["result"] or not asked["result"]["carried"]:
        return None
    rows = {row.about_id: row for row in project.activities.all()}
    articles = list(models.ConstitutionClause.objects.filter(pk__in=rows).order_by("position"))
    copy = articles[0].reading if articles else None
    marks = {clause.pk: mark for mark, clause in constitution_words._kept(copy)} if copy else {}
    by_clause, left_out, before, voted_on = [], [], None, _put_to_the_vote(asked["thread"])
    for article in articles:
        answers = rows[article.pk].answers or {}
        if article.pk in marks:
            before = marks[article.pk]
            # Only what the vote showed is published as the Board's (direction 213).
            put = [found for found in (answers.get("clauses") or {}).values() if _same_words(found["right"]) in voted_on]
            if put:
                by_clause.append((before, put))
        elif answers.get("left_out_right") is False and _same_words(article.words) in voted_on:
            left_out.append({"after": before, "number": article.number, "heading": article.heading,
                             "words": article.words, "note": article.left_out_note, "reason": answers.get("reason", "")})
    return {"on": _day(asked["result"]["at"]), "url": _vote_url(project, asked), "by_clause": by_clause,
            "left_out": left_out, "count": sum(len(found) for _, found in by_clause) + len(left_out)}


service_projects.register(ConstitutionReview())
