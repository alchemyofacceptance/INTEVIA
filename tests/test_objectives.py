from uuid import uuid4

from django.test import TransactionTestCase
from django.urls import reverse

from src.intevia.services import guiding_intentions as gi, root_genesis
from tests import root_genesis_support, test_law_acts as laws
from tests.test_guiding_intentions import arguments
from tests.test_uc1_office_page import signed_in


def make_law(root, actor, kind='ARTICLE'):
    document = laws.Document(actor, content='# Access to Fennimere Meadow\n[#1] Keep the meadow and its allotments open to local people.')
    proposal = laws.adoption(root, document, kind)
    if kind == "MEMBERS_RESOLUTION":
        from dataclasses import replace
        proposal = replace(proposal, resolution_effect="STANDING", resolution_reference="Meadow 12")
    receipt = laws.law.OrganismLawService().adopt_law(laws.command(actor, proposal))
    if receipt.status != 'ADOPT':
        raise AssertionError(receipt.message)
    return proposal, {'binding': proposal.proposal, 'version': document.first.pk}


class Objectives(TransactionTestCase):
    def setUp(self):
        self.root = root_genesis.execute(root_genesis_support.command())
        self.actor = self.root.founder_identity
        root_genesis_support.prepare_root_beta(self.root, self.actor)
        self.org = self.root.organism_id
        self.client = signed_in(self.actor)
        self.listing = reverse('objectives', args=[self.org])

    def make(self):
        self.proposal, self.law = make_law(self.root, self.actor)
        self.args = arguments(self.root, self.actor, citations=[self.law])
        self.args.update(title='Water for every allotment',
                         content='By 2028 every plot at Fennimere Meadow will have a tap within 30 metres.')
        self.created = gi.create_intention(**self.args)
        self.detail = reverse('objective', args=[self.org, self.created['gi']])

    def test_optional_links(self):
        """A failed optional read leaves the main page up and explains the missing links."""
        from unittest.mock import patch
        from django.db import DatabaseError

        self.make()
        circle = self.circle()
        law = reverse('organisation_law_version', args=[self.org, self.law['binding'], 1])
        pages = [reverse('organisation_home', args=[self.org]),
                 reverse('circle_page', args=[self.org, circle.circle_uuid]),
                 reverse('organisation_settings', args=[self.org]) + '?tab=service', law]
        for lookup, urls in [('enabled', pages), ('_from_law', [law])]:
            with patch('core.objective_pages.' + lookup, side_effect=DatabaseError()):
                for url in urls:
                    with self.subTest(lookup=lookup, url=url):
                        response = self.client.get(url)
                        self.assertEqual(response.status_code, 200)
                        self.assertTrue(b'INTEVIA could not check' in response.content)

    def test_current(self):
        """A current intention appears on Our objectives."""
        self.make()
        self.assertContains(self.client.get(self.listing), self.args['title'])

    def end(self):
        from dataclasses import replace
        proposal = replace(self.proposal, proposal=uuid4(), predecessor=self.proposal.proposal,
                           operation='RETIRE', intent='RETIRE')
        receipt = laws.law.OrganismLawService().adopt_law(laws.command(self.actor, proposal))
        self.assertEqual(receipt.status, 'RETIRE')

    def retire(self):
        gi.retire_intention(credential=self.actor.credential, organism_uuid=self.org,
                            gi_uuid=self.created['gi'], predecessor=self.created['version'], request_uuid=uuid4())

    def test_waiting(self):
        """Reading an ended law's intention leaves one question until retirement."""
        self.make()
        self.end()
        title = 'Review ' + self.args['title']
        self.assertContains(self.client.get(self.detail), 'Needs review')
        self.assertContains(self.client.get(reverse('shell')), title, count=1)
        self.retire()
        self.assertNotContains(self.client.get(reverse('shell')), title)

    def test_versions(self):
        """A law links to only the version that relied on it."""
        self.make()
        _, fresh = make_law(self.root, self.actor)
        gi.revise_intention(**(self.args | dict(request_uuid=uuid4(), citations=[fresh],
                            predecessor=self.created['version'], title='A new title')))
        link = reverse('organisation_law_version', args=[self.org, self.law['binding'], 1])
        response = self.client.get(link)
        self.assertContains(response, self.detail + '?version=1')
        self.assertNotContains(response, self.detail + '?version=2')
        self.assertContains(self.client.get(self.detail + '?version=1'), self.args['title'])

    def test_retired(self):
        """Retirement keeps a readable address and a separate list."""
        self.make()
        self.retire()
        self.assertNotContains(self.client.get(self.listing), self.detail)
        self.assertContains(self.client.get(self.listing, {'show': 'retired'}), self.detail)
        self.assertContains(self.client.get(self.detail), 'Retired')

    def test_other(self):
        """Somebody outside an organisation gets the same unavailable page as for one that does not exist."""
        other, _ = laws.ordinary_birth()
        client = signed_in(laws.ordinary_birth()[1])
        key, circle = uuid4(), uuid4()
        for name, rest in [('objectives', []), ('objective_requirement', []), ('circle_objectives', [circle]), ('objective', [key]), ('objective_vote', [key]), ('circle_objective_vote', [circle, key]), ('objective_make', []), ('objective_change', [key, 'revise']), ('objective_change', [key, 'retire'])]:
            responses = [client.get(reverse(name, args=[org, *rest])) for org in (other.organism_id, uuid4())]
            self.assertEqual([r.status_code for r in responses], [404, 404])
            self.assertEqual(responses[0].templates[0].name, responses[1].templates[0].name)

    def circle(self):
        from core.models import Circle
        from src.intevia.services.root_circles import birth_inventory
        birth_inventory(credential=self.actor.credential, organism_uuid=self.org, request_uuid=uuid4())
        return Circle.objects.filter(parent_organism=self.root).order_by("pk").first()

    def test_circle(self):
        """The Circle and organisation entrances reach the same Circle record."""
        circle = self.circle()
        _, law = make_law(self.root, self.actor)
        made = gi.create_intention(**arguments(self.root, self.actor, circle=circle, citations=[law]))
        link = reverse('objective', args=[self.org, made['gi']])
        self.assertContains(self.client.get(reverse('circle_objectives', args=[self.org, circle.circle_uuid])), link)
        self.assertContains(self.client.get(self.listing, {'place': 'all'}), link)
        self.assertNotContains(self.client.get(self.listing), link)

    def form(self, action='create', law=None):
        url = (reverse('objective_make', args=[self.org]) if action == 'create'
               else reverse('objective_change', args=[self.org, self.created['gi'], action]))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = dict(stamp=response.context['stamp'], title='Allotments for everyone',
                    text='Make two accessible plots available.', do='save')
        if law:
            from core.objective_forms import token
            data['law'] = token(law)
        return url, data

    def test_resolution(self):
        """A standing Members’ Resolution alone carries an intention."""
        _, law = make_law(self.root, self.actor, 'MEMBERS_RESOLUTION')
        url, fields = self.form(law=law)
        self.assertContains(self.client.get(url), fields['law'])
        result = self.client.post(url, fields)
        self.assertEqual(result.status_code, 302)
        self.assertContains(self.client.get(result.url), 'Members')

    def test_policy(self):
        """Beside an Article, Policies take one extra press, and a Policy can stand alone."""
        make_law(self.root, self.actor)
        _, law = make_law(self.root, self.actor, 'POLICY')
        url, fields = self.form(law=law)
        self.assertNotContains(self.client.get(url), fields['law'])
        self.assertContains(self.client.post(url, {'stamp': fields['stamp'], 'do': 'more'}), fields['law'])
        self.assertEqual(self.client.post(url, fields | {'extra': 'yes'}).status_code, 302)

    def test_stale(self):
        """Revision keeps an out-of-date draft and refuses to overwrite a newer version."""
        self.make()
        url, fields = self.form('revise', self.law)
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        response = self.client.post(url, fields | dict(text='My second draft'))
        self.assertContains(response, 'My second draft')
        self.assertContains(response, 'reopen the current record')

    def test_confirmation(self):
        """Retirement needs confirmation but no replacement law."""
        self.make()
        self.end()
        url, fields = self.form('retire')
        self.assertContains(self.client.post(url, fields), 'Confirm that')
        self.assertRedirects(self.client.post(url, fields | dict(confirm='yes')), self.detail)

    def test_paging(self):
        """The first tick and the wording survive a move to the second page."""
        for _ in range(12):
            make_law(self.root, self.actor)
        url, fields = self.form()
        first = self.client.get(url).context['listing']['rows'][0]['key']
        fields.pop('do')
        response = self.client.post(url, fields | dict(turn='2', law=first))
        self.assertEqual(response.context['listing']['page'], 2)
        self.assertEqual(response.context['chosen'][0]['key'], first)
        self.assertContains(response, fields['text'])

    def test_cleared(self):
        """Replacing an ended law removes the Home reminder."""
        self.make()
        self.end()
        _, fresh = make_law(self.root, self.actor)
        url, fields = self.form('revise', fresh)
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        self.assertNotContains(self.client.get(reverse('shell')), 'Review ' + self.args['title'])

    def switch(self, clarity=False):
        from tests import cq_settings_support
        self.people = [self.actor, laws.add_member(self.root), laws.add_member(self.root)]
        cq_settings_support.configure(self, dict(credential=self.actor.credential, organism_uuid=self.org),
                                      dict(enabled=True, clarity_stage=clarity))

    def suggest(self, action='create'):
        url, fields = self.form(action, self.law)
        preview = self.client.post(url, fields)
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview.context.get('preview'))
        result = self.client.post(url, fields | dict(preview=preview.context['preview']))
        self.assertEqual(result.status_code, 302)
        return result.url

    def respond(self, url, person, action, **fields):
        client = signed_in(person)
        response = client.get(url)
        self.assertEqual(response.status_code, 200)
        result = client.post(url, dict(stamp=response.context['stamp'], action=action, **fields))
        self.assertEqual(result.status_code, 302, action)

    def test_circle_vote(self):
        """The owning Circle votes on a revision through its own address."""
        from core import models
        from tests import test_circle_operations as ops
        self.circle()
        circle = models.Circle.objects.filter(parent_organism=self.root, kind='GENERIC').first()
        _, self.law = make_law(self.root, self.actor)
        self.created = gi.create_intention(**arguments(self.root, self.actor, circle=circle, citations=[self.law]))
        self.switch()
        helper = ops.CircleOperationsTests()
        helper.lo = self.root
        helper.args = dict(credential=self.actor.credential, organism_uuid=self.org)
        for person in self.people[1:]:
            helper.seat(circle, models.OrganismMembership.objects.get(living_organism=self.root, identity=person))
        url = self.suggest('revise')
        self.assertIn(str(circle.circle_uuid), url)
        self.respond(url, self.actor, 'prepare')
        for person in self.people:
            self.respond(url, person, 'answer', choice='QUALIFIED')
        self.assertEqual(self.client.get(url).context['applied']['version_number'], 2)

    def setting(self):
        return reverse('objective_requirement', args=[self.org])

    def require(self):
        self.assertEqual(self.client.post(self.setting(), dict(required='yes', previous='0')).status_code, 302)

    def test_setting(self):
        """Only the Organisation Coordinator changes the future requirement and a stale form cannot undo it."""
        self.assertFalse(self.client.get(self.setting()).context['required'])
        other = signed_in(laws.add_member(self.root))
        self.assertEqual(other.post(self.setting(), dict(required='yes', previous='0')).status_code, 404)
        self.require()
        result = self.client.post(self.setting(), dict(required='no', previous='0'))
        self.assertTrue(result.context['required'])
        self.assertEqual(result.context['path']['total'], 1)

    def project_fields(self):
        return dict(key=str(uuid4()), name='Lay the north meadow water main',
                    description='Bring water to the northern plots.', leader=str(self.actor.pk),
                    activities='Survey the plots\nLay the pipe\nTest each tap')

    def test_project(self):
        """A new project opens from the intention and keeps its original law and wording after revision."""
        circle = self.circle()
        self.make()
        start = self.client.get(self.detail).context['start']
        form = reverse('service_new', args=[self.org, circle.circle_uuid])
        version = str(self.created['version'])
        self.assertContains(self.client.get(start), form + '?objective=' + version)
        fields = self.project_fields() | dict(objective=version)
        self.assertContains(self.client.post(form, fields | dict(find_objective='yes')), fields['name'])
        made = self.client.post(form, fields)
        self.assertEqual(made.status_code, 302)
        self.assertContains(self.client.get(self.detail), made.url)
        gi.revise_intention(**(self.args | dict(request_uuid=uuid4(), predecessor=self.created['version'],
                                                title='Revised wording')))
        after = self.client.get(made.url)
        self.assertContains(after, self.detail + '?version=1')
        self.assertContains(after, 'Read the later wording')
        self.assertContains(after, str(self.law['binding']))
        self.assertEqual(self.client.post(form, self.project_fields() | dict(objective=version)).status_code, 400)

    def test_required(self):
        """Yes stops nobody while no intention is in force, then excludes an untied project but permits one activity."""
        from core import service_projects
        circle = self.circle()
        url = reverse('service_new', args=[self.org, circle.circle_uuid])
        previous = self.client.post(url, self.project_fields())
        self.assertEqual(previous.status_code, 302)
        self.require()
        self.assertContains(self.client.get(url), 'This project can start without one.')
        self.assertEqual(self.client.post(url, self.project_fields()).status_code, 302)
        self.make()
        self.assertEqual(self.client.get(previous.url).status_code, 200)
        self.assertContains(self.client.post(url, self.project_fields()), 'before starting', status_code=400)
        activity = service_projects.start_activity(circle, self.actor, key=uuid4(), name='Measure one plot',
                                                   description='Measure the width.', holder=None, due_at=None)
        self.assertEqual(activity.activities.count(), 1)

    def test_sibling(self):
        """A Circle's version cannot be chosen for its neighbour."""
        from core import models, service_projects
        self.circle()
        left, right = models.Circle.objects.filter(parent_organism=self.root, kind='GENERIC').order_by('pk')[:2]
        _, law = make_law(self.root, self.actor)
        made = gi.create_intention(**arguments(self.root, self.actor, circle=left, citations=[law]))
        form = reverse('service_new', args=[self.org, right.circle_uuid])
        self.assertNotContains(self.client.get(form), str(made['version']))
        result = self.client.post(form, self.project_fields() | dict(objective=made['version']))
        self.assertEqual(result.status_code, 400)
        self.assertFalse(models.ServiceProject.objects.filter(template_key=service_projects.PLAIN).exists())

    def test_kept(self):
        """A project keeps its reason when the law ends and the intention retires."""
        circle = self.circle()
        self.make()
        url = reverse('service_new', args=[self.org, circle.circle_uuid])
        fields = dict(objective=self.created['version'])
        made = self.client.post(url, self.project_fields() | fields)
        self.end()
        self.assertContains(self.client.get(made.url), 'Needs review')
        self.assertEqual(self.client.post(url, self.project_fields() | fields).status_code, 400)
        self.retire()
        self.assertContains(self.client.get(made.url), 'Retired')
        self.assertContains(self.client.get(self.detail), made.url)

    def test_pages(self):
        """Only readable projects count, with a stable order across three pages of equal names."""
        from core import service_projects
        from unittest.mock import patch
        circle = self.circle()
        self.make()
        projects = [service_projects.start_plain(circle, self.actor, key=uuid4(), name='Survey a plot',
                    description='Measure the distance.', leader=self.actor, due_at=None,
                    objective=self.created['version']) for _ in range(31)]
        original = service_projects.visible
        def without_one(found, reader):
            return [p for p in original(found, reader) if p.pk != projects[0].pk]
        with patch.object(service_projects, 'visible', without_one):
            links = []
            for number in (1, 2, 3):
                shown = self.client.get(self.detail, {'projects_page': number}).context['projects']
                self.assertEqual(shown['total'], 30)
                links.extend(p['url'] for p in shown['rows'])
            self.assertEqual(len(set(links)), 30)
            self.assertNotIn(str(projects[0].project_uuid), ''.join(links))


class DecisionProject(TransactionTestCase):
    def test_decision(self):
        """An ordinary organisation's Board starts a project from its decision and names an intention."""
        from tests import test_service_work as service, test_cq_authority
        board = service.LawsBehindTheWorkTests()
        board.seat()
        board.vote()
        law = board.law()
        person = board.founder
        scope = dict(credential=person.credential, organism_uuid=board.org)
        room = scope | dict(circle_uuid=board.board.circle_uuid)
        proposal = dict(kind='GI', text='Keep the footbridge open in winter.',
                        spec=dict(organism=str(board.org), circle=None, gi=str(uuid4()),
                                  operation='CREATE', predecessor=None, title='Winter access',
                                  citations=[dict(binding=str(law.proposal), version=board.document.first.pk)]))
        ballots = test_cq_authority.CQAuthorityTests()
        journey, ballot = ballots.ballot(room, proposal, board.people)
        ballots.qualification(journey, ballot, board.people)
        version = gi.our_objectives(**scope)['objectives'][0]['current']['version_uuid']
        client = signed_in(board.trustee)
        fields = dict(do='start', kind='several', name='Mend the footbridge', about='Repair the deck.',
                      leader=str(board.trustee.pk), rows='1', a1_name='Buy timber', a1_text='Ask for two quotes.',
                      objective=str(version))
        self.assertContains(client.post(board.form, fields | dict(do='kind')), 'Winter access')
        self.assertContains(client.post(board.form, fields), 'A project names at least one law.', status_code=400)
        response = client.post(board.form, fields | dict(law=str(law.proposal)))
        self.assertEqual(response.status_code, 302)
        self.assertContains(client.get(response.url), 'Winter access')


class BoardDecides(TransactionTestCase):
    """The organisation's own intentions, where its Board can vote."""
    form, suggest, respond = Objectives.form, Objectives.suggest, Objectives.respond

    def seat(self, clarity=False):
        from tests import test_uc2_pages as uc2
        from tests.test_service_work import Voted
        self.root, self.board, *self.people = uc2.seated_board(clarity=clarity, chair_indices=(1,), coordinator_index=2)
        self.lo, self.founder = self.root, self.people[0]
        self.actor, self.org = self.people[2], self.root.organism_id
        self.client = signed_in(self.actor)
        self.member = laws.add_member(self.root)
        self.listing = reverse('objectives', args=[self.org])
        proposal = Voted.law(self)
        self.law = dict(binding=proposal.proposal, version=self.document.first.pk)

    def carry(self, url):
        for person in self.people:
            self.respond(url, person, 'answer', choice='QUALIFIED')
        self.assertTrue(self.client.get(url).context['applied'])
        item = self.client.get(url).context['item']
        self.created, self.detail = dict(gi=item['gi']), item['url']

    def test_board_vote(self):
        """A trustee puts an intention to the Board, its trustees are asked on Home, and its vote alone records it."""
        self.seat()
        make, reader = reverse('objective_make', args=[self.org]), signed_in(self.member)
        page = reader.get(self.listing)
        self.assertContains(page, 'The Board decides the organisation’s own Guiding Intentions, by its vote.')
        self.assertNotContains(page, make)
        self.assertEqual(reader.get(make).status_code, 404)
        url = self.suggest()
        self.assertIn(str(self.board.circle_uuid), url)
        self.assertContains(self.client.get(self.listing), url)
        self.assertEqual(reader.get(url).status_code, 404)
        self.respond(url, self.actor, 'prepare')
        chair = signed_in(self.people[1])
        asked = reverse('discussion_topic', args=[self.org, self.board.circle_uuid, url.rstrip('/').rsplit('/', 1)[1]]) + '#vote'
        self.assertContains(chair.get(reverse('shell')), asked, count=1)
        self.assertNotContains(chair.get(reverse('shell')), url)
        self.assertContains(chair.get(asked), url)
        self.assertNotContains(reader.get(reverse('shell')), asked)
        self.assertNotContains(chair.get(url), 'At least 0')
        self.carry(url)
        for client in (reader, self.client):
            page = client.get(self.detail)
            self.assertContains(page, 'The Board voted on this.')
            self.assertContains(page, 'Made by the Board')
        self.assertContains(page, url)

    def test_member_reads_board_result(self):
        """The intention takes an ordinary member to the exact Board result without opening the private Topic."""
        self.seat()
        vote = self.suggest()
        self.respond(vote, self.actor, 'prepare')
        self.carry(vote)
        reader = signed_in(self.member)
        page = reader.get(self.detail)
        source = page.context['act']['authority_source']
        result = reverse('discussion_result', args=[self.org, self.board.circle_uuid, source['thread'], source['result_post']])
        self.assertEqual(reader.get(vote).status_code, 404)
        self.assertContains(reader.get(result), 'Carried')
        self.assertContains(page, result)

    def test_board_loses_quorum_during_vote(self):
        """An open vote names the Coordinator once the Board can no longer decide the intention."""
        from core import board_seats, models
        from src.intevia.services.clock import database_now
        self.seat()
        url = self.suggest()
        self.respond(url, self.actor, 'prepare')
        chair = self.people[1]
        seat = models.OrganismMembership.objects.get(living_organism=self.root, identity=chair)
        board_seats.end_seat(chair.credential, self.root, board_seats._board(self.root), seat.pk, 'notice', database_now().date())
        page = self.client.get(url)
        self.assertNotContains(page, 'The Board decides this by its vote.')
        self.assertContains(page, 'The Organisation Coordinator decides this now.')

    def test_the_rule_is_in_the_database(self):
        """While the Board can vote no office and no members' vote records one; once it cannot, the Coordinator does and a stale form is refused."""
        from core import board_seats, models
        from src.intevia.services import cq
        from src.intevia.services.clock import database_now
        from tests import test_cq_authority
        self.seat()
        args = arguments(self.root, self.founder, citations=[self.law])
        for route in ('COORDINATOR_ROUTE', 'GOVERNANCE_INTERIM'):
            with self.assertRaises(gi.GIRefused):
                gi.create_intention(**(args | dict(route=route)))
        spec = dict(organism=str(self.org), circle=None, gi=str(uuid4()), operation='CREATE', predecessor=None, title='Winter access',
                    citations=[dict(binding=str(self.law['binding']), version=self.law['version'])])
        members = dict(credential=self.founder.credential, organism_uuid=self.org)
        with self.assertRaisesMessage(cq.CQRefused, 'This board cannot decide this act.'):
            test_cq_authority.CQAuthorityTests().ballot(members, dict(kind='GI', text='Keep it open.', spec=spec), self.people)
        self.client = signed_in(self.founder)
        url, fields = self.form(law=self.law)
        chair = self.people[1]
        seat = models.OrganismMembership.objects.get(living_organism=self.root, identity=chair)
        board_seats.end_seat(chair.credential, self.root, board_seats._board(self.root), seat.pk, 'notice', database_now().date())
        self.assertContains(self.client.post(url, fields), 'reopen the current record')
        with self.assertRaises(gi.GIRefused):
            gi.create_intention(**(args | dict(credential=self.actor.credential)))
        url, fields = self.form(law=self.law)
        self.assertEqual(self.client.post(url, fields).status_code, 302)

    def test_clarity(self):
        """A retirement proposal carries the last wording through clarity and the Board's ballot."""
        self.seat(clarity=True)

        def clear(url):
            self.respond(url, self.actor, 'prepare')
            for person in self.people[:2]:
                self.respond(url, person, 'confirm')
            self.carry(url)
        clear(self.suggest())
        url, fields = self.form('retire')
        fields['confirm'] = 'yes'
        page = self.client.post(url, fields)
        self.assertContains(page, 'Make two accessible plots available.')
        clear(self.client.post(url, fields | dict(preview=page.context['preview'])).url)
        self.assertContains(self.client.get(self.detail), 'Retired by the Board')

    def test_clarity_without_a_ballot(self):
        """If too few trustees are clear, the result explains why no vote opened without claiming answers."""
        from datetime import timedelta
        from intevia.test_postgresql_backend.clock import advance_to
        from src.intevia.services import cq
        self.seat(clarity=True)
        vote = self.suggest()
        self.respond(vote, self.actor, 'prepare')
        stage = self.client.get(vote).context['state']
        advance_to((stage['response_deadline'] or stage['deadline']) + timedelta(days=1))
        cq.catch_up(credential=self.actor.credential)
        page = signed_in(self.people[1]).get(vote)
        self.assertIsNone(page.context['result']['ballot'])
        self.assertContains(page, 'No vote opened.')
        self.assertNotContains(page, 'answered.')
        self.assertNotContains(page, 'Vote closed')

    def test_superseded(self):
        """A second vote on the same predecessor cannot overwrite the first effect."""
        self.seat()
        made = self.suggest()
        self.respond(made, self.actor, 'prepare')
        self.carry(made)
        first, second = self.suggest('revise'), self.suggest('revise')
        for url in (first, second):
            self.respond(url, self.actor, 'prepare')
        for url in (first, second):
            for person in self.people:
                self.respond(url, person, 'answer', choice='QUALIFIED')
        self.assertTrue(self.client.get(first).context['applied'])
        self.assertContains(self.client.get(second), 'No change was recorded')
        self.assertEqual(self.client.get(self.detail).context['item']['number'], 2)


class EveryOrganisation(TransactionTestCase):
    make, end, form, switch = Objectives.make, Objectives.end, Objectives.form, Objectives.switch
    suggest, respond = Objectives.suggest, Objectives.respond

    def setUp(self):
        self.root, self.actor = laws.ordinary_birth()
        self.org, self.client = self.root.organism_id, signed_in(self.actor)
        self.listing = reverse('objectives', args=[self.org])

    def test_first_law(self):
        """With no law of its own an organisation is led to add one, and meets the form once a Policy is in force."""
        form, add = reverse('objective_make', args=[self.org]), reverse('policy_add', args=[self.org])
        member = signed_in(laws.add_member(self.root))
        for page in (self.listing, form):
            response = self.client.get(page)
            self.assertContains(response, 'A law of your own comes first')
            self.assertContains(response, add)
            self.assertNotContains(response, 'name="title"')
        self.assertNotContains(self.client.get(self.listing), form)
        self.assertContains(member.get(self.listing), 'Ask an Organisation Coordinator about adding a law.')
        self.assertNotContains(member.get(self.listing), add)
        _, law = make_law(self.root, self.actor, 'POLICY')
        self.assertContains(self.client.get(self.listing), form)
        url, fields = self.form(law=law)
        self.assertContains(self.client.get(url), fields['law'])
        self.assertEqual(self.client.post(url, fields).status_code, 302)

    def test_circle_law_is_local(self):
        """A law for one Circle is acknowledged there without saying the whole organisation has no laws."""
        from src.intevia.services import circle_commands
        from tests.test_guiding_intentions import local_law
        circle = circle_commands.form(credential=self.actor.credential, organism_uuid=self.org,
                                      circle_uuid=uuid4(), request_uuid=uuid4(), kind='GENERIC',
                                      purpose='Keep the orchard open')
        local_law(self.root, self.actor, circle=circle)
        local = self.client.get(reverse('circle_objectives', args=[self.org, circle.circle_uuid]))
        self.assertNotContains(local, 'A law of your own comes first')
        page = self.client.get(self.listing)
        self.assertContains(page, 'A law of your own comes first')
        self.assertNotContains(page, 'has none yet.')
        self.assertContains(page, 'has no law of its own in force that applies here.')

    def test_no_board(self):
        """With voting on and no Board the Organisation Coordinator decides, and a member reads their name and proposes nothing."""
        from src.intevia.services.person_names import shown
        _, self.law = make_law(self.root, self.actor)
        self.switch()
        reader = signed_in(self.people[1])
        self.assertContains(reader.get(self.listing), shown(self.actor) + ', the Organisation Coordinator, decides')
        self.assertEqual(reader.get(reverse('objective_make', args=[self.org])).status_code, 404)
        url, fields = self.form(law=self.law)
        made = self.client.post(url, fields)
        self.assertEqual(made.status_code, 302)
        self.assertContains(self.client.get(made.url), 'The Organisation Coordinator decided.')

    def test_settings(self):
        """The requirement is offered and starts at No, and the switch for public documents stays with INTEVIA."""
        page = self.client.get(reverse('organisation_settings', args=[self.org]) + '?tab=service')
        self.assertContains(page, reverse('objective_requirement', args=[self.org]))
        self.assertFalse(page.context['public_library_switch'])
        self.assertFalse(self.client.get(reverse('objective_requirement', args=[self.org])).context['required'])

    def test_many(self):
        """Nine intentions with their laws and projects ask no more questions than three."""
        from core import service_projects
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from tests.test_uc1_record_names import form_generic
        from core import models
        place = form_generic(self.root, self.actor, 'Allotments', short_label='Allotments')
        circle = models.Circle.objects.get(circle_uuid=getattr(place, 'circle_uuid', place))
        self.make()

        def add(count):
            for _ in range(count):
                _, law = make_law(self.root, self.actor)
                made = gi.create_intention(**arguments(self.root, self.actor, citations=[self.law, law]))
                for version in (made['version'], self.created['version']):
                    service_projects.start_plain(circle, self.actor, key=uuid4(), name='Survey a plot', description='Measure it.',
                                                 leader=self.actor, due_at=None, objective=version)

        def asked():
            totals = []
            for url in (self.listing, self.detail, reverse('service_new', args=[self.org, circle.circle_uuid]),
                        reverse('organisation_law_version', args=[self.org, self.law['binding'], 1])):
                self.client.get(url)
                with CaptureQueriesContext(connection) as queries:
                    self.assertEqual(self.client.get(url).status_code, 200)
                totals.append(len(queries))
            return totals

        add(2)
        three = asked()
        add(6)
        self.assertEqual(asked(), three)
