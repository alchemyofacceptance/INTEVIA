"""Account pages mounted once by the site. Each view also guards direct requests."""

from django.urls import path

from . import join, passwords, verification
from .second_step import setup, sign_in

urlpatterns = [
    path("join/", join.join, name="account-join"),
    path("join/check/", verification.check_email, name="account-check"),
    path("join/correct/", verification.check_email, {"correct": True}, name="account-correct"),
    path("join/confirm/", verification.confirm, name="account-confirm"),
    path("you/password/", passwords.change, name="account-change"),
    path("forgotten-password/", passwords.forgotten, name="account-forgotten"),
    path("choose-password/", passwords.reset, name="account-reset"),
    path("you/two-factor/", setup.start, name="second-step-setup"),
    path("you/two-factor/scan/", setup.scan, name="second-step-scan"),
    path("you/two-factor/finish/", setup.finish, name="second-step-finish"),
    path("you/two-factor/cancel/", setup.cancel, name="second-step-cancel"),
    path("login/code/", sign_in.code, name="second-step-code"),
    path("login/recovery-code/", sign_in.recovery, name="second-step-recovery"),
    path("login/no-code/", sign_in.no_code, name="second-step-no-code"),
]
