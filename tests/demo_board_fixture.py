"""Shared PostgreSQL board setup without the optional browser dependency."""
from dataclasses import replace
from unittest.mock import patch

from core import demonstration as demo
from tests import test_board_discussion_count as fx
from contextlib import contextmanager


@contextmanager
def founding():
    service=fx.law.formation.OrganismFormationService
    native=service.found_living_organism
    register=fx.law.support.register_test_learner
    with patch.object(fx.law.support,"register_test_learner",
                      lambda **kwargs:register(**(kwargs | {"display_name":"Rowan Vale"}))), patch.object(service,"found_living_organism",lambda svc,cmd:native(
        svc,replace(cmd,demonstration=True,name="Fennimere Meadow Trust"))):
        yield


def join(owner):
    people=demo.create_people(owner, owner.founder_identity,3)
    person=people[fx.law.models.OrganismMembership.objects.filter(living_organism=owner).count()-1]
    demo.admit(owner,owner.founder_identity,person)
    return person
