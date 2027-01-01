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

from core import event_calendar, event_month
from core import home_discussions, home_memberships
from core.accounts.common import TOO_MANY_WRONG_PASSWORDS, count_wrong_password, wrong_passwords_held
from core.cache import personal_response
from core.forms import ProductAuthenticationForm
from core.models import Identity
from core.session import SESSION_SECOND_STEP_REQUIRED_KEY, bind_identity_session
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

	typed = request.POST.get("username", "") if request.method == "POST" else ""
	if request.method == "POST" and wrong_passwords_held(request, typed):
		# Too many failed sign-ins from this place. It is refused before any password is checked.
		return render(request, "core/login.html", {
			"form": ProductAuthenticationForm(request=request), "problem": TOO_MANY_WRONG_PASSWORDS,
		}, status=429)
	form = ProductAuthenticationForm(request=request, data=request.POST or None)
	status = 200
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
				from core.accounts.second_step import sign_in

				# With two-factor authentication on, no signed-in session is made here.
				held = sign_in.after_password(request, identity, form.cleaned_data["password"])
				if held is None:
					login(request, credential)
					bind_identity_session(request, identity)
					from core.event_hours import remember_browser
					remember_browser(request, identity)
					if identity.access_state == Identity.AccessState.RESTRICTED:
						return redirect(reverse("restricted"))
					if sign_in.must_set_up(identity):
						# An Organisation Coordinator sets it up before anything else.
						request.session[SESSION_SECOND_STEP_REQUIRED_KEY] = True
						if application_entry.has_return(request):
							return application_entry.setup_for_application(request, request.GET["application"])
						return redirect(reverse("second-step-setup"))
					return application_entry.login_destination(request)
				if not isinstance(held, str):
					return held
				form.add_error(None, held or SIGNIN_UNAVAILABLE)
				if held == sign_in.SLOW_DOWN:
					# Too many tries. The words are the same; the answer says so to a program as well.
					status = 429
	if request.method == "POST" and any(
		error.code in ("invalid_login", "inactive") for error in form.non_field_errors().as_data()
	):
		count_wrong_password(request, typed)
	# A refusal carried from the code pages is shown once, as a refusal.
	problem = request.session.pop("second_step_problem", None) if request.method == "GET" else None
	return render(request, "core/login.html", {"form": form, "problem": problem}, status=status)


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
	from core.founding import progress

	try:
		belongs = bool(home_memberships.candidate_organisations(request, request.intevia_identity))
	except Exception as exc:
		# Home stands without this read, and the door stays quiet.
		logging.getLogger(__name__).error("Home could not read the person's organisations. %s", type(exc).__name__)
		belongs = True
	return render(request, "core/shell.html", {"home": home, "belongs": belongs, "calendar": event_calendar.calendar(request.intevia_identity, 3), "discussions": home_discussions.home_cards(request),
		"birthing": progress.home_links(request.intevia_identity)})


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
def event_list(request: HttpRequest, tab: str = "month") -> HttpResponse:
	person = request.intevia_identity
	keep = event_month.kept(request)
	shown = ({"calendar": event_calendar.calendar(person)} if tab == "list" else
		{"month": event_month.month(person, request.GET.get("month"), request.GET.get("day"), keep)})
	return render(request, "core/event_list.html", dict(
		shown, events=EventReadService.home(person).events, keep=f"?{keep}" if keep else "",
		plan=event_month.plan_address(request, keep)))


@personal_response
@login_required(login_url="login")
@require_GET
def event_detail(request: HttpRequest, event_id: str) -> HttpResponse:
	try:
		event = EventReadService.present_event(request.intevia_identity, event_id)
	except EventNotVisible as exc:
		raise Http404("Event not found") from exc
	return render(request, "core/event_detail.html", {"event": event})


def _event_return(request, event_id):
	from core.templatetags.f0_ui import _frame_memberships
	org = request.GET.get("org")
	url = reverse("event-detail", args=[event_id])
	if org and any(str(item) == org for item in _frame_memberships(request.intevia_identity)):
		url += f"?org={org}"
	return redirect(url)


def _registration_success_response(request, event_id, outcome):
	messages.info(request, REGISTRATION_OUTCOME_MESSAGES[outcome])
	return _event_return(request, event_id)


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
		return _event_return(request, event_id)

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
