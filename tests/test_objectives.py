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
                 reverse('organisation_settings', args=[self.org]), law]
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
        """A real subscriber and a missing organisation get the same unavailable page."""
        other, founder = laws.ordinary_birth()
        client = signed_in(founder)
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
        """Policies take one extra press and a Policy can stand alone."""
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

    def test_vote(self):
        """A member proposal has no effect until the members vote on its attached words."""
        self.make()
        self.switch()
        url = self.suggest()
        self.assertContains(self.client.get(self.listing), url)
        self.respond(url, self.actor, 'prepare')
        self.assertContains(self.client.get(reverse('shell')), url)
        for person in self.people:
            self.respond(url, person, 'answer', choice='QUALIFIED')
        result = self.client.get(url)
        self.assertTrue(result.context['applied'])
        self.assertContains(self.client.get(result.context['item']['url']), url)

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

    def test_switch(self):
        """A direct draft cannot pass through a switch to voting."""
        self.make()
        url, fields = self.form('revise', self.law)
        self.switch()
        self.assertContains(self.client.post(url, fields), 'reopen the current record')
        self.assertContains(self.client.get(self.detail), 'Version 1')

    def test_clarity(self):
        """A retirement proposal carries the last wording through clarity and a ballot."""
        self.make()
        self.switch(True)
        url, fields = self.form('retire')
        fields['confirm'] = 'yes'
        page = self.client.post(url, fields)
        self.assertContains(page, self.args['content'])
        vote = self.client.post(url, fields | dict(preview=page.context['preview'])).url
        self.respond(vote, self.actor, 'prepare')
        for person in self.people[1:]:
            self.respond(vote, person, 'confirm')
        for person in self.people:
            self.respond(vote, person, 'answer', choice='QUALIFIED')
        self.assertContains(self.client.get(self.detail), 'Retired')

    def test_superseded(self):
        """A second vote on the same predecessor cannot overwrite the first effect."""
        self.make()
        self.switch()
        first, second = self.suggest('revise'), self.suggest('revise')
        for url in (first, second):
            self.respond(url, self.actor, 'prepare')
        for url in (first, second):
            for person in self.people:
                self.respond(url, person, 'answer', choice='QUALIFIED')
        self.assertTrue(self.client.get(first).context['applied'])
        self.assertContains(self.client.get(second), 'No change was recorded')
        self.assertEqual(self.client.get(self.detail).context['item']['number'], 2)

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
        """Yesterday's untied work survives Yes, which now excludes a new project but permits one activity."""
        from core import service_projects
        circle = self.circle()
        url = reverse('service_new', args=[self.org, circle.circle_uuid])
        previous = self.client.post(url, self.project_fields())
        self.assertEqual(previous.status_code, 302)
        self.require()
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
        """Exercise the Board start using a seated Board fixture, substituting only the rollout flag."""
        from unittest.mock import patch
        from tests import test_service_work as service, test_cq_authority
        board = service.LawsBehindTheWorkTests()
        board.seat()
        board.vote()
        law = board.law()
        person = board.founder
        scope = dict(credential=person.credential, organism_uuid=board.org)
        proposal = dict(kind='GI', text='Keep the footbridge open in winter.',
                        spec=dict(organism=str(board.org), circle=None, gi=str(uuid4()),
                                  operation='CREATE', predecessor=None, title='Winter access',
                                  citations=[dict(binding=str(law.proposal), version=board.document.first.pk)]))
        ballots = test_cq_authority.CQAuthorityTests()
        journey, ballot = ballots.ballot(scope, proposal, board.people)
        ballots.qualification(journey, ballot, board.people)
        version = gi.our_objectives(**scope)['objectives'][0]['current']['version_uuid']
        client = signed_in(board.trustee)
        fields = dict(do='start', kind='several', name='Mend the footbridge', about='Repair the deck.',
                      leader=str(board.trustee.pk), rows='1', a1_name='Buy timber', a1_text='Ask for two quotes.',
                      objective=str(version))
        self.assertNotContains(client.post(board.form, fields | dict(do='kind')), 'Winter access')
        with patch('core.objective_pages.enabled', return_value=True):
            self.assertContains(client.post(board.form, fields | dict(do='kind')), 'Winter access')
            self.assertContains(client.post(board.form, fields), 'A project names at least one law.', status_code=400)
            response = client.post(board.form, fields | dict(law=str(law.proposal)))
            self.assertEqual(response.status_code, 302)
            self.assertContains(client.get(response.url), 'Winter access')
