"""The admin site: staff alone, with two-factor authentication on, and the account records shown there."""
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.shortcuts import redirect

from core.care_identity import CARE_ID, RESERVED_NAME, reserved_name
from core.models import ConstitutionTemplate, Identity


def staff_passed(request):
    """Staff who signed in on the site's own page and passed two-factor authentication."""
    user = request.user
    if not (user.is_active and user.is_staff):
        return False
    identity = getattr(request, "intevia_identity", None)
    second = getattr(identity, "secondstep", None)
    # The session middleware has already matched this session to the current tag.
    return (identity is not None and identity.identity_id != CARE_ID
            and second is not None and second.sealed is not None)


def staff_sign_in(request, extra_context=None):
    """Django's own sign-in form is gone. Staff sign in as everyone does."""
    if request.user.is_authenticated:
        messages.error(request, "The admin opens to staff who have turned on two-factor authentication.")
        return redirect("f0-you")
    return redirect("login")


class AddUserForm(AdminUserCreationForm):
    def clean_username(self):
        if reserved_name(self.cleaned_data["username"]):
            raise ValidationError(RESERVED_NAME, code="reserved")
        return super().clean_username()


class EditUserForm(UserChangeForm):
    def clean_username(self):
        name = self.cleaned_data["username"]
        if name != self.instance.username and reserved_name(name):
            raise ValidationError(RESERVED_NAME, code="reserved")
        return name


admin.site.login = staff_sign_in
admin.site.has_permission = staff_passed
admin.site.unregister(User)


@admin.register(User)
class GovernedUserAdmin(UserAdmin):
    add_form = AddUserForm
    form = EditUserForm

    def get_queryset(self, request):
        from django.db.models.expressions import RawSQL
        return super().get_queryset(request).exclude(pk__in=RawSQL("SELECT account FROM demo_subject", ()))

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj is not None and Identity.objects.filter(identity_id=CARE_ID, credential=obj).exists():
            return (*fields, "username")
        return fields


@admin.register(ConstitutionTemplate)
class ConstitutionTemplateAdmin(admin.ModelAdmin):
    # The INTEVIA Operations Circle keeps these (capture VP4). A change in the law is a new version
    # with its own date of effect; an earlier version stays, because imports name the version that read them.
    list_display = ("label", "jurisdiction", "version", "in_effect_from", "in_effect_until", "offered")
    list_filter = ("offered", "jurisdiction")

    def has_delete_permission(self, request, obj=None):
        return False
