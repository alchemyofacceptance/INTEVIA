"""Sign-in, sign-out, Home, events, registration and attendance."""
import logging

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.db import connection
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core import home_discussions
from core.cache import personal_response
from core.forms import ProductAuthenticationForm
from core.models import Identity
from core.session import bind_identity_session
from src.intevia.services.event_read_service import (
	EventNotVisible,
	EventReadService,
)
from src.intevia.services.event_self_registration_service import (
	EventSelfRegistrationService,
	SelfRegistrationOutcome,
)
from src.intevia.services.organism_application_authority import (
	ProductionGovernedRegistrationFactSource,
)


REGISTRATION_OUTCOME_MESSAGES = {
	SelfRegistrationOutcome.EXISTING: "A current registration record already exists for you.",
	SelfRegistrationOutcome.UNAVAILABLE: "Registration is not available through this surface for this Event.",
	SelfRegistrationOutcome.ACCOUNT_REFUSAL: "This registration cannot be completed through this account.",
	SelfRegistrationOutcome.CREATED: "Your registration record has been created.",
}
REGISTRATION_NOT_COMPLETED = (
	"We could not complete the registration right now. No registration was created."
)
REGISTRATION_INDETERMINATE = (
	"We could not confirm the result. Return to the Event page to check the current registration record."
)
SIGNIN_UNAVAILABLE = "Unable to sign in with those credentials."
SIGNIN_REGISTRATION_INCOMPLETE_MESSAGE = (
	"Sign-in was refused because no governed registration effective and known at "
	"sign-in was found for this identity. Check how the account was created and "
	"whether registration completed. Resolve it through the supported registration "
	"process; do not bypass the registration check."
)
signin_logger = logging.getLogger("intevia.signin")


def _registration_missing_at_signin(identity: Identity) -> bool:
	if identity.access_state not in {
		Identity.AccessState.ACTIVE,
		Identity.AccessState.RESTRICTED,
	}:
		return False
	with connection.cursor() as cursor:
		cursor.execute("SELECT public.intevia_clock_instant()")
		known_at = cursor.fetchone()[0]
	if ProductionGovernedRegistrationFactSource().reference_at(
		identity.identity_id,
		known_at,
		known_at,
	) is not None:
		return False
	signin_logger.warning(
		"%s | %s | %s",
		"SIGNIN_REGISTRATION_INCOMPLETE",
		SIGNIN_REGISTRATION_INCOMPLETE_MESSAGE,
		identity.identity_id,
	)
	return True


@personal_response
@require_http_methods(["GET", "POST"])
def product_login(request: HttpRequest) -> HttpResponse:
	from core import application_entry

	if request.user.is_authenticated:
		try:
			identity = Identity.objects.get(credential=request.user)
		except Identity.DoesNotExist:
			logout(request)
		else:
			if identity.access_state == Identity.AccessState.RESTRICTED:
				return redirect(reverse("restricted"))
			if identity.access_state == Identity.AccessState.ACTIVE:
				return application_entry.login_destination(request)

	form = ProductAuthenticationForm(request=request, data=request.POST or None)
	if request.method == "POST" and form.is_valid():
		credential = form.get_user()
		try:
			identity = Identity.objects.get(credential=credential)
		except (Identity.DoesNotExist, Identity.MultipleObjectsReturned):
			form.add_error(None, SIGNIN_UNAVAILABLE)
		else:
			if identity.access_state not in {
				Identity.AccessState.ACTIVE,
				Identity.AccessState.RESTRICTED,
			}:
				form.add_error(None, SIGNIN_UNAVAILABLE)
			elif _registration_missing_at_signin(identity):
				if application_entry.has_return(request):
					return application_entry.access_card(request)
				form.add_error(None, SIGNIN_UNAVAILABLE)
			else:
				login(request, credential)
				bind_identity_session(request, identity)
				if identity.access_state == Identity.AccessState.RESTRICTED:
					return redirect(reverse("restricted"))
				return application_entry.login_destination(request)
	return render(request, "core/login.html", {"form": form})


@personal_response
@login_required(login_url="login")
@require_GET
def shell(request: HttpRequest) -> HttpResponse:
	"""Show the signed-in person's Home page.

	Require sign-in and a GET request. Read the person's events
	with EventReadService.home and both cards with home_cards.
	Render the Home page. Mark the response private and no-store
	and vary it by Cookie.
	"""
	home = EventReadService.home(request.intevia_identity)
	return render(request, "core/shell.html", {"home": home, "discussions": home_discussions.home_cards(request)})


@personal_response
@login_required(login_url="login")
@require_GET
def restricted(request: HttpRequest) -> HttpResponse:
	identity = request.intevia_identity
	if identity.access_state != Identity.AccessState.RESTRICTED:
		return redirect(reverse("shell"))
	return render(request, "core/restricted.html", {"identity": identity})


@personal_response
@login_required(login_url="login")
@require_GET
def event_list(request: HttpRequest) -> HttpResponse:
	home = EventReadService.home(request.intevia_identity)
	return render(request, "core/event_list.html", {"events": home.events})


@personal_response
@login_required(login_url="login")
@require_GET
def event_detail(request: HttpRequest, event_id: str) -> HttpResponse:
	try:
		event = EventReadService.present_event(request.intevia_identity, event_id)
	except EventNotVisible as exc:
		raise Http404("Event not found") from exc
	return render(request, "core/event_detail.html", {"event": event})


def _registration_success_response(request, event_id, outcome):
	messages.info(request, REGISTRATION_OUTCOME_MESSAGES[outcome])
	return redirect(reverse("event-detail", args=[event_id]))


@personal_response
@login_required(login_url="login")
@require_POST
def register_self(request: HttpRequest, event_id: str) -> HttpResponse:
	try:
		outcome = EventSelfRegistrationService().attempt(
			credential=request.user,
			identity=request.intevia_identity,
			event_id=event_id,
		)
	except EventNotVisible as exc:
		raise Http404("Event not found") from exc
	except Exception:
		messages.info(request, REGISTRATION_NOT_COMPLETED)
		return redirect(reverse("event-detail", args=[event_id]))

	try:
		return _registration_success_response(request, event_id, outcome)
	except Exception:
		return HttpResponse(REGISTRATION_INDETERMINATE, status=500)


@personal_response
@login_required(login_url="login")
@require_GET
def registration_detail(
	request: HttpRequest,
	event_id: str,
	registration_id: str,
) -> HttpResponse:
	try:
		history = EventReadService.registration_history(
			request.intevia_identity,
			event_id,
			registration_id=registration_id,
		)
	except EventNotVisible as exc:
		raise Http404("Registration not found") from exc
	return render(
		request,
		"core/record_history.html",
		{"history": history},
	)


@personal_response
@login_required(login_url="login")
@require_GET
def registration_history(request: HttpRequest, event_id: str) -> HttpResponse:
	try:
		history = EventReadService.registration_history(
			request.intevia_identity,
			event_id,
		)
	except EventNotVisible as exc:
		raise Http404("Event not found") from exc
	return render(request, "core/record_history.html", {"history": history})


@personal_response
@login_required(login_url="login")
@require_GET
def attendance_detail(request: HttpRequest, event_id: str) -> HttpResponse:
	try:
		event = EventReadService.present_event(request.intevia_identity, event_id)
	except EventNotVisible as exc:
		raise Http404("Event not found") from exc
	return render(request, "core/attendance_detail.html", {"event": event})


@personal_response
@login_required(login_url="login")
@require_GET
def attendance_history(request: HttpRequest, event_id: str) -> HttpResponse:
	try:
		history = EventReadService.attendance_history(
			request.intevia_identity,
			event_id,
		)
	except EventNotVisible as exc:
		raise Http404("Event not found") from exc
	return render(request, "core/record_history.html", {"history": history})


@require_POST
def product_logout(request: HttpRequest) -> HttpResponse:
	logout(request)
	return redirect(reverse("login"))
