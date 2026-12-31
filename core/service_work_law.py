"""The laws that work made from a decision rests on: chosen in the form, kept in their exact version, and checked.

They are checked when somebody starts an activity and when somebody finishes one. A law found changed makes one
question for each change, and only the Chair of the Board answers it. Nothing stops meanwhile, but the work is complete
only when each question has its answer.
"""
from django.db import transaction
from django.urls import reverse

from core import law_find, models, service_projects
from core.service_projects import Refused, Status
from src.intevia.services import discussion, law_records, library_laws

ENDED = (Status.COMPLETE, Status.STOPPED)
ONE_LAW = "A project names at least one law. Find one, and tick it."
GONE = "A law that you ticked is no longer in force in that version, so INTEVIA took it out. Find it again."
MOST = 30  # Laws drawn from one search. More of them need more words.


def keep(project, org, bindings):
    """Keep each law in the version in force now. Called where the work is started, in its own transaction."""
    live = {row["binding"]: row["version"] for row in law_records.laws_in_force(org)}
    if any(binding not in live for binding in bindings):
        raise Refused(GONE)
    models.ServiceWorkLaw.objects.bulk_create([
        models.ServiceWorkLaw(project=project, binding_uuid=binding, version_id=live[binding])
        for binding in dict.fromkeys(bindings)])


def _in_its_place(org, binding):
    """What is in force now where this law stood: itself, what took its place, or None."""
    rows = discussion._rows("""
        WITH RECURSIVE line(binding,resource,scope,n) AS (
            SELECT b.binding_uuid,b.resource_id,b.scope_key,0 FROM public.core_organismlawbinding b WHERE b.binding_uuid=%s
            UNION ALL
            SELECT s.binding_uuid,s.resource_id,s.scope_key,n+1 FROM line
              JOIN public.core_organismlawending x ON x.binding_id=line.binding
              JOIN public.core_organismlawbinding s ON s.binding_uuid=x.successor_id WHERE n<500)
        SELECT l.binding,l.version,l.effective_from
          FROM public.l_laws_at(%s,public.intevia_clock_statement(),public.intevia_clock_statement()) l
         WHERE EXISTS(SELECT FROM line WHERE line.binding=l.binding OR (line.resource=l.resource AND line.scope=l.scope))
         ORDER BY l.binding=%s DESC, EXISTS(SELECT FROM line WHERE line.binding=l.binding) DESC, l.effective_from DESC
         LIMIT 1""", [binding, org, binding])
    return rows[0] if rows else None


def check(project, row, by, *, finishing):
    """Ask once about each law that is not as it was when the work started, or as it was when the Chair last answered."""
    org = project.living_organism.organism_id
    for law in project.laws.all():
        last = law.questions.last()
        before = last.now_binding if last else law.binding_uuid
        now = _in_its_place(org, before or law.binding_uuid)
        if (now and now["binding"]) == before:
            continue
        models.ServiceWorkQuestion.objects.get_or_create(
            law=law, now_binding=now and now["binding"], defaults={
                "now_version_id": now and now["version"], "now_from": now and now["effective_from"], "activity": row,
                "finishing": finishing, "found_by": by, "found_at": service_projects._now()})


def open_questions(project):
    return models.ServiceWorkQuestion.objects.filter(law__project=project, matters__isnull=True)


def chair(board):
    """The person who chairs this Board now, or None."""
    now = "public.intevia_clock_statement()"
    found = discussion._rows(f"""
        SELECT m.identity_id AS person FROM public.core_contextualroleassignment a
          JOIN public.core_organismmembership m ON m.id=a.membership_id
         WHERE a.id=public.cmt_board_chair(%s,{now},{now}) AND a.circle_id IS NULL""", [board.parent_organism_id])
    return found[0]["person"] if found else None


def may_answer(board, identity):
    from core import service_work
    return service_projects.may_start(board, identity) and service_work.trustee_now(board, identity)


@transaction.atomic
def answer(question, identity, matters, why):
    """The Chair of the Board alone says whether the change matters, with a reason."""
    from core import service_work
    project = service_projects.lock(question.law.project)
    if not may_answer(service_work.on(project).board, identity):
        raise Refused("Only the Chair of the Board answers this. Nothing was recorded.")
    if project.status in ENDED:
        raise Refused("This work has ended, so there is nothing to answer. Nothing was recorded.")
    if not why.strip():
        raise Refused("Say why in a few words.")
    if not models.ServiceWorkQuestion.objects.filter(pk=question.pk, matters__isnull=True).update(
            matters=matters, why=why.strip(), answered_by=identity, answered_at=service_projects._now()):
        raise Refused("This has been answered already. Nothing was changed.")
    from core.home_notices import tell
    tell("law", question.pk)
    service_work.close(project)


# What a reader is shown. A law that they may not open is left out, with its question.

class Reader:
    """Gives this reader the versions that work names, each released by the read that the law's own page uses."""

    def __init__(self, request, org):
        self._prepare(request.user, org)

    @classmethod
    def for_credential(cls, credential, org):
        reader = cls.__new__(cls)
        reader._prepare(credential, org)
        return reader

    def _prepare(self, credential, org):
        self.credential, self.org, self.seen = credential, org, {}
        try:
            self.current = library_laws.our_laws(credential=credential, organism_uuid=org)
        except library_laws.LawReadUnavailable:
            self.current = None

    def law(self, binding, number):
        """The title, the number, the address and the row of one version, or None."""
        if self.current is None:
            return None
        if (binding, number) not in self.seen:
            try:
                row, _ = library_laws._released_version(
                    {"credential": self.credential, "organism_uuid": self.org, "database_alias": "default"}, binding, number, self.current)
                mark, = library_laws.law_display_rows(self.org, [row])
                found = {"title": mark["title"], "version": number, "row": row,
                         "url": reverse("organisation_law_version", args=[self.org, binding, number])}
            except library_laws.LawReadUnavailable:
                found = None
            self.seen[binding, number] = found
        return self.seen[binding, number]

    def kept(self, project):
        return list(filter(None, (self.law(law.binding_uuid, law.version.version_number)
                                  for law in project.laws.select_related("version"))))

    def questions(self, project):
        """Each question that this reader may be told of, with the version before it and the one after, the oldest first."""
        found, before = [], {}
        rows = models.ServiceWorkQuestion.objects.filter(law__project=project).select_related(
            "law__version", "now_version", "activity").order_by("pk")
        for one in rows:
            was = before.get(one.law_id) or (one.law.binding_uuid, one.law.version.version_number)
            old = self.law(*was)
            new = self.law(one.now_binding, one.now_version.version_number) if one.now_binding else None
            if one.now_binding:
                before[one.law_id] = one.now_binding, one.now_version.version_number
            if old and (new or not one.now_binding):
                found.append({"question": one, "was": old, "now": new, "first": was[0] == one.law.binding_uuid})
        return found


class Chosen:
    """The laws in the form that starts work: those ticked, and those found."""

    def __init__(self, request, org, result, do):
        data, sent = request.POST, request.method == "POST"
        self.gone = False
        with transaction.atomic():
            release = library_laws.our_laws(credential=request.user, organism_uuid=org)
            live = {str(row["binding"]): row for row in release["laws"]}
            # A law that the vote itself adopted is ticked when the form opens.
            wanted = dict.fromkeys([*data.getlist("law"), *data.getlist("law_new")] if sent else [str(result)])
            self.gone = sent and any(one not in live for one in wanted)
            rows = [live[one] for one in wanted if one in live]
            self.bindings = [row["binding"] for row in rows]
            self.laws = [{"binding": mark["binding"], "title": mark["title"], "version": mark["version_number"],
                          "url": reverse("organisation_law_version", args=[org, mark["binding"], mark["version_number"]])}
                         for mark in library_laws.law_display_rows(org, rows)] if rows else []
            words = law_find.asked({} if do == "law_in" else data, "law_") | {"show": law_find.NOW}
            words["any"] = any(words[name] for name in ("words", "kind", "circle", "held", "from", "to"))
            self.find = law_find.find(request.user, org, words, release=release)
        self.find["fields"] = [one for one in self.find["fields"] if one["name"] != "show"]
        found = [one for one in self.find["found"] or () if one["binding"] not in self.bindings]
        self.found, self.said = found[:MOST], ""
        if self.find["found"] is not None:
            total = len(self.find["found"])
            self.said = ("No law in force matches this search." if not total else "1 law in force matches." if total == 1
                         else f"{total} laws in force match.")
            if len(found) > MOST:
                self.said += f" The first {MOST} are below. Type more words to find fewer."
            elif total and not found:
                self.said += " It is ticked already." if total == 1 else " They are ticked already."
