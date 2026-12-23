"""The one hold that Germinate, Birth and Continue share, so one organisation takes one press at a time."""

import logging

from django.shortcuts import render

from core import one_press

log = logging.getLogger(__name__)
Taken = one_press.Taken
# Said to the click that finds the hold taken. It cannot say that nothing has changed: the first click may be changing it.
BUSY = ("INTEVIA is still working on your last click for this organisation. This can happen if you click twice, "
        "or have it open in two tabs. Your second click saved nothing. Go back to see what was saved.")


# Said by a settings page that finds the hold taken. The other change may be another Coordinator's.
BUSY_ELSEWHERE = ("INTEVIA is still working on another change for this organisation. Your change was not saved. "
                  "Go back to see what was saved, then try again.")


def hold(organisation):
    return hold_by_id(organisation.organism_id)


def hold_by_id(organism_id):
    # The same hold, for a page that knows the organisation by its id alone.
    return one_press.hold("founding:" + str(organism_id))


def busy(request, step):
    log.warning("%s refused. Another press holds this organisation. This press recorded nothing.", step)
    return render(request, "core/founding/continue.html", {"error": BUSY}, status=409)
