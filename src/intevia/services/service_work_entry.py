"""Route one service work command through the product's own authority and clock."""

from dataclasses import replace

from django.contrib.auth.models import User
from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist, ValidationError
from django.db import DatabaseError, InterfaceError, connections, transaction
from django.utils.connection import ConnectionDoesNotExist

from src.intevia.services import service_activity_service as writer
from src.intevia.services import service_work_words as words
from src.intevia.services.service_authority import (
    ServiceCommandAction as Action,
    ServiceCommandAuthority,
    ServiceCommandNotAuthorised,
)
from src.intevia.services.service_work_authority import CommandProvider
from src.intevia.services.service_work_scope import WorkScope, require


class ServiceWorkRefused(Exception):
    pass


_Service = writer.ServiceActivityService
_ROUTES = {
    writer.CreateServiceActivityCommand: (Action.CREATE, _Service.create_service_activity),
    writer.AssignServiceActivityCommand: (Action.ASSIGN, _Service.assign_service_activity),
    writer.AcceptServiceAssignmentCommand: (Action.ACCEPT_ASSIGNMENT, _Service.accept_service_assignment),
    writer.DeclineServiceAssignmentCommand: (Action.DECLINE_ASSIGNMENT, _Service.decline_service_assignment),
    writer.SubmitServiceWorkCommand: (Action.SUBMIT_WORK, _Service.submit_service_work),
    writer.ReviewServiceWorkCommand: (Action.REVIEW_WORK, _Service.review_service_work),
    writer.CompleteServiceActivityCommand: (Action.COMPLETE_ACTIVITY, _Service.complete_service_activity),
    writer.CancelServiceActivityCommand: (Action.CANCEL_ACTIVITY, _Service.cancel_service_activity),
}


def _limit_wait(connection):
    # The entry owns the outer transaction. LOCAL ends at commit or rollback.
    with connection.cursor() as cursor:
        cursor.execute("SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name = 'lock_timeout'")
        milliseconds, = cursor.fetchone()
        if milliseconds == 0 or milliseconds > 1000:
            cursor.execute("SET LOCAL lock_timeout = '1000ms'")


def _perform(alias, scope, command):
    route = _ROUTES.get(type(command))
    require(route is not None and type(scope) is WorkScope)
    require(type(alias) is str and bool(alias))
    require(isinstance(command.credential, User) and command.credential.pk is not None)
    require(command.credential._state.db == alias)
    action, method = route
    origin = scope.origin
    if action is Action.CREATE:
        # The product supplies the selection. Generate the stored origin here.
        require(command.initiating_domain is writer.InitiatingDomain.SERVICE)
        require(command.initiating_domain_reference in ("", origin))
        command = replace(command, initiating_domain_reference=origin)

    connection = connections[alias]
    require(connection.vendor == "postgresql" and connection.get_autocommit())
    with transaction.atomic(using=alias, durable=True):
        _limit_wait(connection)
        provider = CommandProvider(alias, scope, action, command)
        service = _Service(
            authority=ServiceCommandAuthority(provider=provider, database_alias=alias),
            clock=provider.evaluation_time,
            database_alias=alias,
        )
        return method(service, command)


def perform_service_work(*, scope: WorkScope, command, alias="default"):
    # The caller supplies a command built with the signed-in account. No
    # privilege, decision, provider, clock or method name comes from the caller.
    try:
        return _perform(alias, scope, command)
    except (DatabaseError, InterfaceError) as error:
        cause = error.__cause__
        state = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
        message = words.BUSY if state in ("55P03", "40P01") else words.UNCERTAIN
    except (
        ServiceCommandNotAuthorised, writer.ServiceActivityCommandError,
        ObjectDoesNotExist, MultipleObjectsReturned, ValidationError,
        ConnectionDoesNotExist, ValueError, TypeError, OverflowError,
    ):
        # No independent viewer check here. Do not disclose existence, body,
        # membership, custody, record details or state via more specific text.
        message = words.PRIVATE
    # Outside the handler, retain no raw database exception on the public error.
    raise ServiceWorkRefused(message)
