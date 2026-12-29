"""Show the current application question and submit a reason against that same version."""

from core import application_actions as actions
from core.accounts.common import entry_wait
from django.shortcuts import render
from django.urls import reverse
from src.intevia.services import organism_application_service as service


def question(request, target, *, link_serial=None):
    directory = reverse("organisation_directory")
    mine = reverse("my_applications")
    heading = "Apply to join " + target.name
    parents = [("Organisation", reverse("f0-organisation")), ("Find an organisation", directory)]
    scope = (target.organism_id, target.question_version_uuid)
    bound = (request, heading, parents)
    if not target.question or not target.question_version_uuid:
        return actions.message(*bound, service._QUESTION_CHANGED, "Open application", request.path)
    if not target.maximum:
        return actions.message(*bound, service._REASON_UNAVAILABLE, "Try again", request.path)

    def form(answer="", length=0, error=None, wait=None):
        if error:
            actions.log.warning("Application reason refused. %s", error)
        total = "at least 180" if length < 180 else f"{target.maximum:,}"
        return render(request, "core/application_reason.html", {
            "heading": heading, "ancestors": parents, "question": target.question,
            "intent": actions.intent(request, "send", *scope), "answer": answer,
            "maximum": str(target.maximum), "maximum_label": f"{target.maximum:,}",
            "count": f"{length:,} of {total} characters", "error": error, "wait_lines": wait,
        }, status=429 if wait else 422 if error else 200)

    if request.method != "POST":
        return form()
    key = actions.confirmed(request, "send", *scope, fields=("reason",))
    if not key:
        return actions.message(*bound, service._QUESTION_CHANGED, "Open application", request.path)
    raw = request.POST["reason"]
    try:
        command = service.SubmitApplicationCommand(
            **actions.command_fields(request, key), living_organism_id=target.organism_id,
            question_version_uuid=target.question_version_uuid, answer=raw)
        try:
            command = service._reason_command(command)
        except service.S015ApplicationRefused as exc:
            return form(error=str(exc))
        length = len(command.answer)
        if length < 180 or length > target.maximum:
            missing = 180 - length
            change = (f"Add {missing} more character{'s' if missing != 1 else ''} to reach 180."
                      if missing > 0 else f"Shorten your reason to {target.maximum:,} characters or fewer.")
            return form(raw, length, "We could not send your application because of the length of your reason. "
                        f"No application was sent. {change} Then send it again. "
                        "If you need help, ask an Organisation Coordinator.")
        wait = entry_wait(request, "apply", account=str(request.intevia_identity.identity_id))
        if wait:
            response = form(raw, length, wait=wait[:2])
            response["Retry-After"] = str(wait[2])
            return response
        actions.gateway().submit_application(command, link_serial=link_serial)
    except actions.REFUSALS as exc:
        actions.log.warning("Submission refused. %s", type(exc).__name__)
        if str(exc) == service._QUESTION_CHANGED:
            return actions.message(*bound, service._QUESTION_CHANGED, "Open application", request.path)
        if str(exc) == service._REASON_UNAVAILABLE or "length of your reason" in str(exc):
            return actions.message(*bound, service._REASON_UNAVAILABLE, "Try again", request.path)
        return actions.message(*bound, "We could not send your application. This application is no longer available. "
                               "No application was sent. Check My applications. If you need help, ask an "
                               "Organisation Coordinator.", "My applications", mine)
    except Exception as exc:
        actions.log.warning("Submission result unknown. %s", type(exc).__name__)
        return actions.message(*bound, "We could not confirm whether your application was sent. We lost contact "
                               "before we could check the result. It may have been recorded. Check My applications "
                               "before sending anything again. If you need help, ask an Organisation Coordinator.",
                               "My applications", mine, kind="warning", status=503)
    response = actions.message(*bound, f"You applied to join {target.name}.", "My applications", mine,
                           kind="success", status=200)
    response._draft_saved = True
    return response
