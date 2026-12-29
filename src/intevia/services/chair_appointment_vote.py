"""One composite command for the Board's fixed Chair-appointment Suggestion.

The command, not its page, owns the outer transaction. Its refusal rolls the
opening, subject and initiation back together; the normal CQ outer boundary
also translates a busy database.
"""
from uuid import UUID, uuid4

from src.intevia.services import cq, discussion, discussion_posts, member_navigation


class AppointmentChanged(Exception):
    pass


class ConstitutionUnresolved(Exception):
    pass


def ask_board(*, credential, org, office, appointment, token):
    from core.chair_end_vote import TITLE, _read, _running
    with cq.command_atomic():
        actor, owner, board, appointments = _read(credential, org, office)
        if (token["actor"], token["epoch"], token["org"], token["office"], token["appointment"]) != (
                actor.pk, actor.access_epoch, str(org), str(office), str(appointment)):
            raise member_navigation.NavigationUnavailable()
        thread = UUID(token["thread"])
        replay = discussion._rows("""SELECT s.thread_uuid AS thread
            FROM public.core_chairappointmentvote s JOIN public.core_contextualroleassignment a ON a.id=s.assignment_id
            WHERE s.thread_uuid=%s AND a.assignment_uuid=%s""", [thread, appointment])
        if replay:
            return board, replay[0]["thread"]
        target = next((row for row in appointments if row["appointment"] == appointment), None)
        if target is None or str(target["head"]) != token["head"]:
            raise AppointmentChanged()
        if not board["default_rule"]:
            raise ConstitutionUnresolved()
        running = _running(target["assignment"])
        if running is not None:
            return board, running
        scope = dict(credential=credential, organism_uuid=org, circle_uuid=board["circle_uuid"])
        discussion.ensure_board(**scope, request_uuid=uuid4())
        category = next((row["category_uuid"] for row in discussion.board_categories(**scope)["categories"]
                         if row["functional_code"] == "DISCUSSION" and not row.get("retired")), None)
        if category is None:
            raise member_navigation.NavigationUnavailable()
        opening = discussion_posts.start_topic(**scope, category_uuid=category, thread_uuid=thread,
            post_uuid=uuid4(), request_uuid=uuid4(), title=TITLE, markdown=target["words"], topic_type="SUGGESTION")
        discussion._rows("""INSERT INTO public.core_chairappointmentvote(thread_uuid,assignment_id,head_id,version_uuid)
            VALUES(%s,%s,%s,%s)""", [thread, target["assignment"], target["head_id"], opening["version"]])
        cq.put_forward(**scope, thread_uuid=thread, version_uuid=opening["version"], request_uuid=uuid4())
        return board, thread
