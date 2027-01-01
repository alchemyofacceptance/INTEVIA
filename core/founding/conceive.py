"""Step 1 of 3 of Birthing: the founder names the organisation and says why it exists."""

import logging
import unicodedata
from uuid import UUID, uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.http import require_http_methods

from core.cache import personal_response
from core.founding import entry, progress
from core.models import LivingOrganism, OrganismCommandReceipt, PlatformTermsVersion
from core.text_editor_field import TextEditor, TextEditorField
from src.intevia.services import inherited_laws
from src.intevia.services import organism_formation_service as formation
from src.intevia.services.clock import database_now
from src.intevia.services.organism_authority import S015AuthorityDenied

log = logging.getLogger(__name__)
_SALT = "founding.conceive"
NAME = "Give your organisation a name."
NAME_LINE = "Use one line of at most 90 characters for the name."
PURPOSE = "Say why the organisation exists."
VISION = "Add a vision. One sentence is enough for now."
NAME_UNUSABLE = "That name can't be used. Choose another."
TERMS = "You need to accept the terms for your organisation."
TERMS_MISSING = "INTEVIA's terms are not available just now. Nothing has changed. Please try again later."
STALE = "This page was open too long or in another session. Nothing has changed. Check your answers and press again."
FAILURE = "We could not record this. Nothing has changed. Please try again."
HALF = "We couldn't finish that step. Nothing is lost."
STEP_UNREAD = "We could not confirm that the step was finished. Nothing is lost."
NEW_TERMS = ("INTEVIA's terms changed while this page was open. Nothing has changed. "
             "Read version {version} and tick the box again.")
UNCONFIRMED = ("We could not confirm the result. Your answers are kept on this page. "
               "Choose \"Conceive this organisation\" again to repeat the same request.")
_NAME_CODES = ("LO_NAME_UNAVAILABLE", "LO_NAME_REQUIRED")
_SUPERSEDED = "FOUNDING_TERMS_VERSION_SUPERSEDED"


def _long(field_id, required_message=""):
    return TextEditorField(
        required=bool(required_message), error_messages={"required": required_message},
        widget=TextEditor(grammar="simple Markdown 1", attrs={"id": field_id, "rows": 3},
                          required_message=required_message or None))


class ConceiveForm(forms.Form):
    name = forms.CharField(max_length=90, error_messages={"required": NAME, "max_length": NAME_LINE},
                           widget=forms.TextInput(attrs={"id": "conceive-name", "autocomplete": "organization"}))
    purpose = _long("conceive-purpose", PURPOSE)
    vision = _long("conceive-vision", VISION)
    mission = _long("conceive-mission")
    values = _long("conceive-values")
    terms = forms.BooleanField(error_messages={"required": TERMS})

    def clean_name(self):
        name = unicodedata.normalize("NFC", self.cleaned_data["name"])
        if "\n" in name or "\r" in name:
            raise forms.ValidationError(NAME_LINE)
        from core import reserved_names
        reserved = reserved_names.organisation_refusal(name)
        if reserved:
            raise forms.ValidationError(reserved)
        return name

    def _words(self, field, required_message=""):
        words = unicodedata.normalize("NFC", self.cleaned_data.get(field) or "")
        if required_message and not words.strip():
            raise forms.ValidationError(required_message)
        return words if words.strip() else None

    def clean_purpose(self):
        return self._words("purpose", PURPOSE)

    def clean_vision(self):
        return self._words("vision", VISION)

    def clean_mission(self):
        return self._words("mission")

    def clean_values(self):
        return self._words("values")


def terms_in_force(at):
    # The same choice the founding authority makes, so the page offers the version it will accept.
    eligible = PlatformTermsVersion.objects.filter(effective_from__lte=at, recorded_at__lte=at)
    superseded = eligible.filter(supersedes__isnull=False).values_list("supersedes_id", flat=True)
    return eligible.exclude(pk__in=superseded).order_by("-effective_from", "-recorded_at", "-pk").first()


def _scope(request):
    marker = "demo:" if getattr(request, "demo_start", False) else ""
    person = request.intevia_identity
    return marker + salted_hmac(_SALT, repr((request.session.session_key, request.user.pk, person.pk, person.access_epoch)),
                       algorithm="sha256").hexdigest()


def _page(request, form, terms, error=None, status=200, command=None, ask_again=False):
    if form.is_bound and ask_again:
        # Other terms, or a form whose terms cannot be told: the tick was for something else, so it is asked again.
        # Under the same terms the tick stays with the other answers. It records nothing until the form is accepted.
        # The answers are judged as they were sent, before the tick is cleared.
        form.is_valid()
        kept = form.data.copy()
        kept.pop("terms", None)
        form.data = kept
    # The command carries the terms version this page shows, so the founder accepts what they were shown.
    # A page shown after an uncertain result keeps its original command, so a repeat is the same request.
    command = command or signing.dumps([_scope(request), uuid4().hex, str(terms.terms_version_uuid)], salt=_SALT)
    if request.demo_start:
        form.fields["name"].widget.attrs.update(maxlength=83)
    typed = form["name"].value() or ""
    return render(request, "core/founding/conceive.html", {
        "demo": request.demo_start, "form": form, "terms": terms, "error": error, "command": command,
        "typed_name": typed.strip() if isinstance(typed, str) else "",
    }, status=status)


def _refused(request, form, terms, cause, error, status, ask_again=False):
    log.warning("Conceive refused. %s", cause)
    return _page(request, form, terms, error, status, ask_again=ask_again)


def _record(request, details, terms, key):
    found = formation.OrganismFormationService(clock=database_now).found_living_organism(
        formation.FoundLivingOrganismCommand(
            credential=request.user, demonstration=getattr(request,"demo_start",False), name=details["name"], purpose=details["purpose"], vision=details["vision"],
            mission=details["mission"], values=details["values"],
            accepted_terms_version_uuid=terms.terms_version_uuid,
            request_reference="birth:" + key + ":CONCEIVE", idempotency_key=key + ":CONCEIVE"))
    return found.living_organism_uuid


def _founded(request, key):
    """The organisation this founder's own command founded, read from its receipt. A matching name is no proof."""
    receipt = OrganismCommandReceipt.objects.filter(
        actor=request.intevia_identity, idempotency_key=key + ":CONCEIVE",
        request_reference="birth:" + key + ":CONCEIVE").first()
    found = receipt.result_payload.get("living_organism_uuid") if receipt else None
    return UUID(str(found)) if found else None


def germinating(request, organism_uuid, key):
    formation.OrganismPhaseAdvanceService(clock=database_now).advance_phase(formation.PhaseAdvanceCommand(
        credential=request.user, living_organism_uuid=organism_uuid, from_phase="CONCEIVING",
        to_phase="GERMINATING", request_reference="birth:" + key + ":GERMINATING",
        idempotency_key=key + ":GERMINATING"))


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def conceive(request, demonstration=False):
    from core.demonstration import open_for
    request.demo_start = demonstration
    if demonstration:
        current = open_for(request.intevia_identity)
        if current:
            return redirect("organisation_home", org=current)
    post = request.method == "POST"
    waiting = entry.unmet(request.intevia_identity, request.path)
    if waiting:
        for step in waiting:
            log.warning("Birth an organisation refused. %s", step["cause"])
        return render(request, "core/founding/before_you_start.html", {"steps": waiting}, status=403)
    terms = terms_in_force(database_now())
    if terms is None:
        log.error("Conceive refused. No platform terms version is in force.")
        return render(request, "core/founding/before_you_start.html", {"error": TERMS_MISSING}, status=503)
    # Said before the form is filled in, and not after (direction 175).
    try:
        waiting = inherited_laws.opening(terms)
    except Exception as exc:
        log.error("Conceive could not read whether INTEVIA is open. %s", type(exc).__name__)
        return render(request, "core/founding/before_you_start.html", {"error": TERMS_MISSING}, status=503)
    if waiting:
        for cause in waiting:
            log.warning("Conceive refused. INTEVIA is not open yet. %s", cause)
        return render(request, "core/founding/before_you_start.html", {"error": inherited_laws.NOT_OPEN}, status=503)
    if not post:
        return _page(request, ConceiveForm(label_suffix=""), terms)
    form = ConceiveForm(request.POST, label_suffix="")
    try:
        binding, key, shown = signing.loads(request.POST.get("command", ""), salt=_SALT, max_age=6 * 3600)
        if binding != _scope(request) or type(key) is not str or type(shown) is not str:
            raise ValueError("another session")
    except (signing.BadSignature, ValueError, TypeError):
        return _refused(request, form, terms, "Confirmation missing, old or from another session.", STALE, 400, ask_again=True)
    original = request.POST["command"]
    # This same command may already have founded the organisation, whatever the terms are now.
    try:
        earlier = _founded(request, key)
    except Exception as exc:
        log.error("Conceive receipt unavailable. %s", type(exc).__name__)
        return _page(request, form, terms, UNCONFIRMED, 503, command=original)
    if earlier:
        return redirect("founding-continue", org=earlier)
    if shown != str(terms.terms_version_uuid):
        # Keep the answers and ask for the version now in force to be read and accepted. The form goes as it was
        # sent: the page judges it before it clears the tick, so a founder who ticked is not told they never did.
        return _refused(request, form, terms,
                        "The terms shown are no longer in force.", NEW_TERMS.format(version=terms.version_label), 409, ask_again=True)
    if not form.is_valid():
        for field, errors in form.errors.items():
            log.warning("Conceive refused. %s: %s", field, "; ".join(errors))
        return _page(request, form, terms, status=400)
    details = form.cleaned_data
    if "[demo]" in details["name"].casefold() or (demonstration and len(details["name"]) > 83):
        form.add_error("name", "Leave out [DEMO]. Use up to 83 characters." if demonstration else "The label [DEMO] is reserved.")
        return _page(request, form, terms, status=400)
    try:
        organism_uuid = _record(request, details, terms, key)
        if demonstration:
            details["name"] += " [DEMO]"
    except S015AuthorityDenied as exc:
        code = getattr(getattr(exc, "refusal_code", None), "value", "")
        if code == _SUPERSEDED:
            # The terms were replaced after this page's own comparison. The founding compared them again
            # inside its own transaction and founded nothing. The version now in force is shown and asked.
            try:
                current = terms_in_force(database_now())
            except Exception as unread:
                log.error("Conceive could not read the terms in force. %s", type(unread).__name__)
                current = None
            if current is not None:
                return _refused(request, form, current, "The terms were replaced before the founding was recorded.",
                                NEW_TERMS.format(version=current.version_label), 409, ask_again=True)
        if code in _NAME_CODES:
            form.add_error("name", NAME_UNUSABLE)
            return _refused(request, form, terms, code, None, 409)
        return _refused(request, form, terms, code or type(exc).__name__, FAILURE, 409)
    except Exception as exc:
        # Unknown driver and intake errors can contain private parameters. The founding may have been
        # recorded before the reply was lost, so the founder's own receipt decides, never a guess.
        log.error("Conceive failed. %s", type(exc).__name__)
        try:
            organism_uuid = _founded(request, key)
        except Exception as unread:
            log.error("Conceive receipt unavailable. %s", type(unread).__name__)
            organism_uuid = None
        if organism_uuid is None:
            return _page(request, form, terms, UNCONFIRMED, 503, command=original)
    try:
        germinating(request, organism_uuid, key)
    except Exception as exc:
        # The organisation exists. Never say nothing changed. Coming back finishes this move.
        log.error("Conceived, but the move to Germinating failed. %s", type(exc).__name__)
        # Continue may have made the move first. The record is read again before any failure is said.
        try:
            conceived = LivingOrganism.objects.get(organism_id=organism_uuid)
            moved = progress.read(conceived)["next"] != progress.FINISH_CONCEIVE
        except Exception as unread:
            log.error("Conceived; the phase could not be read back. %s", type(unread).__name__)
            moved = None
        if moved is None:
            messages.warning(request, f"{details['name']} is conceived. {STEP_UNREAD}")
        elif not moved:
            messages.warning(request, f"{details['name']} is conceived. {HALF}")
        if not moved:
            return redirect("founding-continue", org=organism_uuid)
    messages.success(request, f"{details['name']} is conceived.")
    return redirect("founding-continue", org=organism_uuid)
