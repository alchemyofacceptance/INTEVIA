"""
URL configuration for intevia project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from core.accounts import terms
from core import cancelled_event_email_pages, event_guests, circle_events, event_calendar, event_hours, event_month, waiting_email
from django.urls import include, path, re_path, register_converter
from core import objective_pages, objective_forms, objective_vote, objective_work

from core import sealed_referral
from core import sealed_editors
from core import sealed_pages
from core import board_clarity, board_meeting_pages, collective_voice_pages
from core import education_pages as education
from core import library_public_pages
from core import announcements as news, what_changed_pages
from core import library_pages, reading_list_pages as reading, study_note_pages as notes
from core import my_courses, organisation_people
from core import home_notices, information_request_pages, my_service
from core import support_pages, law_flag_pages, removal_decision, privacy_office_pages, meeting_rules_pages
from core import application_personal, voting_policy_board, voting_policy_pages, voting_rules_check, voting_rules_page
from core import application_office
from core import application_case
from core import application_decision
from core import application_settings
from core import application_entry, glossary, ilc_pages, record_check, policy_pages, policy_suggestions, bundle_pages, independent_pages
from core import election_pages
from core import board_offices, minutes_pages
from core import service_pages
from core import service_work_pages
from core import election_nominate
from core import election_rule
from core import election_rules
from core import office_holders, chair_appointment, chair_end_vote
from core import board_confirmation
from core.founding import constitution_words
from core import board_seats, circle_birth, circle_join, circle_recovery, circle_requests_policy, circle_settings, coordinator_waiting, discussion_edit, discussion_forms, discussion_pages, discussion_picker, discussion_vote, law_pages, organisation_assistance, organisation_pages, policy_add, ui_views, views

handler500 = "core.page_failure.server_error"

# Only the ten ordinary discussion routes below accept the explicit members address.
# The shared views and reversals keep None as the service's organisation scope.
class MembersDiscussion:
    regex = "members"

    def to_python(self, value):
        return None

    def to_url(self, value):
        if value is not None:
            raise ValueError
        return "members"


register_converter(MembersDiscussion, "members")

urlpatterns = [
    path("", include("core.accounts.urls")),
    path("", include("core.founding.urls")),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/<uuid:thread>/result/<uuid:result>/suggest-payment/',
         independent_pages.restart_payment, name='restart_payment'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/independent/<str:operation>/',
         independent_pages.action, name="independent_action"),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/split/',
         bundle_pages.split, name="bundle_split"),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/parts/<str:purpose>/edit/',
         bundle_pages.edit, name="bundle_edit"),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/add-policy/',
         policy_suggestions.compose, {"bundle": True}, name="bundle_policy"),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/alternative/',
         policy_suggestions.compose, name='alternative_policy_suggestion'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/withdraw-policy/',
         policy_suggestions.withdraw, name='withdraw_policy_suggestion'),
    path('intevia/<uuid:org>/laws/suggestions/new/', policy_suggestions.compose, name='policy_suggestion'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/results/<uuid:result>/suggest-policy/',
         policy_suggestions.compose, name='result_policy_suggestion'),
    path('glossary/', glossary.glossary_page, name='glossary'),
    path('explore/', ui_views.placeholder, {"section": "explore"}, name='f0-explore'),
    path('intevia/', organisation_pages.entry, name='f0-organisation'),
    path('intevia/find/', application_entry.destination, name='organisation_directory'),
    path('intevia/applications/', application_entry.destination, name='my_applications'),
    path('intevia/apply/<str:token>/', application_entry.apply, name='organisation_apply'),
    path('intevia/applications/<uuid:case>/', application_personal.detail, name='my_application'),
    path('intevia/applications/<uuid:case>/withdraw/', application_personal.withdraw, name='withdraw_application'),
    path('intevia/<uuid:org>/applications/', application_office.queue, name='application_queue'),
    path('intevia/<uuid:org>/applications/<uuid:case>/', application_case.detail, name='office_application'),
    path('intevia/<uuid:org>/applications/<uuid:case>/claim/', application_case.claim, name='claim_application'),
    path('intevia/<uuid:org>/applications/<uuid:case>/accept/', application_decision.accept, name='accept_application'),
    path('intevia/<uuid:org>/applications/<uuid:case>/decline/', application_decision.decline, name='decline_application'),
    path('intevia/<uuid:org>/settings/applications/', application_settings.settings, name='application_settings'),
    path('intevia/<uuid:org>/settings/applications/link/', application_settings.link, name='application_link'),
    path('intevia/<uuid:org>/settings/applications/link/replace/', application_settings.replace_link,
         name='application_link_replace'),
    path('intevia/<uuid:org>/', organisation_pages.home, name='organisation_home'),
    path('intevia/<uuid:org>/coordinator/', organisation_pages.organisation_recovery, name='organisation_recovery'),
    path('intevia/<uuid:org>/circles/', organisation_pages.circles, name='organisation_circles'),
    path('intevia/<uuid:org>/setting-up/', organisation_pages.setting_up, name='organisation_setting_up'),
    path('intevia/<uuid:org>/people/', organisation_people.people, name='organisation_people'),
    path('intevia/<uuid:org>/people/<uuid:membership>/', organisation_people.member, name='organisation_member'),
    path('intevia/<uuid:org>/leave/', organisation_pages.organisation_leave, name='organisation_leave'),
    path('intevia/<uuid:org>/support-looks/', support_pages.organisation_looks, name='organisation_support_looks'),
    path("announcements/<uuid:reference>/", news.detail, name="news_detail"),
    path('intevia/<uuid:org>/circles/<uuid:circle>/announcements/', news.manage, name='news_manage'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/announcements/<uuid:reference>/correct/', news.edit, name='news_correct'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/announcements/write/', news.edit, name='news_write'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/announcements/<uuid:key>/', news.edit, name='news_edit'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/announcements/<uuid:key>/preview/', news.preview, name='news_preview'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/announcements/<uuid:key>/publish/', news.publish, name='news_publish'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/announcements/<uuid:key>/published/', news.done, name='news_done'),
    path('intevia/<uuid:org>/settings/public-library/', library_public_pages.switch, name='library_public_switch'),
    path('intevia/<uuid:org>/settings/', organisation_pages.organisation_settings, name='organisation_settings'),
    path('intevia/<uuid:org>/settings/circle-requests/', circle_requests_policy.page, name='circle_requests_policy'),
    path('intevia/<uuid:org>/settings/voting/', voting_rules_page.page, name='voting_rules'),
    path("intevia/<uuid:org>/board/seals/", sealed_pages.records, name="sealed_records"),
    path("intevia/<uuid:org>/board/seals/<uuid:key>/", sealed_pages.records, name="sealed_record"),
    path("intevia/<uuid:org>/board/seals/<uuid:key>/decision/", sealed_referral.page, name="sealed_referral"),
    path("intevia/<uuid:org>/board/seals/<uuid:key>/notes/", sealed_referral.notes, name="sealed_notes"),
    path("intevia/<uuid:org>/board/seals/<uuid:key>/words/", sealed_editors.page, name="sealed_words"),
    path("intevia/<uuid:org>/board/seals/<uuid:key>/words/<uuid:version>/", sealed_editors.page, name="sealed_revise"),
    path("intevia/<uuid:org>/board/seals/<uuid:key>/check/", sealed_editors.check, name="sealed_check"),
    path("intevia/<uuid:org>/board/seals/new/<slug:kind>/", sealed_pages.confirm, name="seal_new"),
    path("intevia/<uuid:org>/board/meetings/<uuid:meeting>/seals/", sealed_pages.records, name="meeting_seals"),
    path("intevia/<uuid:org>/board/meetings/<uuid:meeting>/seals/new/<slug:kind>/", sealed_pages.confirm, name="seal_in_meeting"),
    path("intevia/<uuid:org>/board/meetings/", board_meeting_pages.index, name="board_meetings"),
    path("intevia/<uuid:org>/board/meetings/call/", board_meeting_pages.call, name="board_meeting_call"),
    path("intevia/<uuid:org>/board/meetings/<uuid:meeting>/cancel/", board_meeting_pages.cancel, name="board_meeting_cancel"),
    path("intevia/<uuid:org>/board/meetings/<uuid:meeting>/", board_meeting_pages.detail, name="board_meeting"),
    path("intevia/<uuid:org>/board/meetings/<uuid:meeting>/business/", board_meeting_pages.agenda, name="board_meeting_agenda"),
    path("intevia/<uuid:org>/board/meetings/<uuid:meeting>/status/", board_meeting_pages.status, name="board_meeting_status"),
    path("intevia/<uuid:org>/settings/voting/policy/", voting_policy_pages.start, name="voting_policy"),
    path("intevia/<uuid:org>/settings/voting/policy/check/", voting_policy_pages.check, name="voting_policy_check"),
    path("intevia/<uuid:org>/settings/voting/policy/text/<uuid:thread>/", voting_policy_board.text, name="voting_policy_text"),
    path("intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/withdraw-voting-policy/", voting_policy_board.withdraw, name="voting_policy_withdraw"),
    path("intevia/<uuid:org>/settings/voting/policy/<slug:step>/", voting_policy_pages.step, name="voting_policy_step"),
    path("intevia/<uuid:org>/settings/voting/outside/", voting_rules_page.outside, name="outside_meeting"),
    path('intevia/<uuid:org>/settings/voting/by-hand/', voting_rules_page.by_hand, name='voting_rules_by_hand'),
    path('intevia/<uuid:org>/settings/voting/check/', voting_rules_check.page, name='voting_rules_check'),
    path('intevia/<uuid:org>/settings/voting/rounding/', voting_rules_page.rounding, name='voting_rules_rounding'),
    path('intevia/<uuid:org>/settings/assistance/', organisation_assistance.change_assistance, name='organisation_assistance_change'),
    path('education/', education.screen, name='education_home'),
    path('intevia/<uuid:org>/education/', education.screen, name='education_org'),
    path('intevia/<uuid:org>/education/picker/', education.picker, name='education_picker'),
    path('intevia/<uuid:org>/education/<slug:task>/', education.screen, name='education_task'),
    path('library/', library_pages.entry, name='library_entry'),
    path('terms/', terms.terms, name='terms'),
    path('what-has-changed/', what_changed_pages.all_releases, name='what_has_changed'),
    path('what-has-changed/<str:release>/', what_changed_pages.one_release, name='what_has_changed_release'),
    path('library/public/', library_public_pages.visitor_list, name='library_public_list'),
    path('library/public/<uuid:key>/v/<int:number>/', library_public_pages.visitor_document, name='library_public_document'),
    path('library/public/<uuid:key>/v/<int:number>/report/', library_public_pages.visitor_report, name='library_public_report'),
    path('library/public/privacy/<int:report_id>/', library_public_pages.hold, name='library_public_hold'),
    path('documents/<uuid:document_key>/', library_pages.document, name='library_document'),
    path('documents/<uuid:document_key>/v/<int:version_number>/', library_pages.document,
         name='library_document_version'),
    path('documents/<uuid:document_key>/listing/', library_pages.listing, name='library_document_listing'),
    path('documents/<uuid:document_key>/keeper/', library_pages.keeper, name='library_document_keeper'),
    path('documents/<uuid:document_key>/hand-over/', information_request_pages.ask, name='library_document_hand_over'),
    path('requests/<uuid:key>/answer/', information_request_pages.answer, name='information_request_answer'),
    re_path(r'^documents(?:/.*)?\Z', library_pages.document, name='library_unavailable'),
    path('intevia/<uuid:org>/library/<uuid:key>/public/<int:number>/', library_public_pages.request_page, name='library_public_request'),
    path('intevia/<uuid:org>/library/<uuid:document_key>/review/', library_pages.review, name='library_document_review'),
    path('intevia/<uuid:org>/library/<uuid:document_key>/edit/<int:version_number>/', library_pages.edit, name='library_document_edit'),
    path('intevia/<uuid:org>/library/<uuid:document_key>/new-version/<int:number>/', library_pages.new_version, name='library_document_new_version'),
    path('intevia/<uuid:org>/library/add/', library_pages.add, name='library_document_add'),
    path('intevia/<uuid:org>/library/', library_pages.home, name='organisation_library'),
    path("intevia/<uuid:org>/objectives/", objective_pages.objectives, name="objectives"),
    path("intevia/<uuid:org>/settings/objectives/", objective_work.requirement, name="objective_requirement"),
    path("intevia/<uuid:org>/objectives/votes/<uuid:thread>/", objective_vote.vote, name="objective_vote"),
    path("intevia/<uuid:org>/circles/<uuid:circle>/objectives/votes/<uuid:thread>/", objective_vote.vote, name="circle_objective_vote"),
    path("intevia/<uuid:org>/objectives/make/", objective_forms.edit, name="objective_make"),
    path("intevia/<uuid:org>/objectives/<uuid:key>/<str:op>/", objective_forms.edit, name="objective_change"),
    path("intevia/<uuid:org>/circles/<uuid:circle>/objectives/", objective_pages.objectives, name="circle_objectives"),
    path("intevia/<uuid:org>/objectives/<uuid:key>/", objective_pages.objective, name="objective"),
    path('intevia/<uuid:org>/laws/', law_pages.law_list, name='organisation_laws'),
    path('intevia/<uuid:org>/laws/constitution-document/', constitution_words.document, name='constitution_document'),
    path('intevia/<uuid:org>/laws/election-rule/', election_rule.rule, name='election_rule'),
    path('intevia/<uuid:org>/laws/election-rules/', election_rules.rules, name='election_rules'),
    path('intevia/<uuid:org>/board/meeting-rules/', meeting_rules_pages.page, name='board_meeting_rules'),
    path('intevia/<uuid:org>/board/offices/', board_offices.page, name='board_offices'),
    path('intevia/<uuid:org>/board/minutes/', minutes_pages.page, name='board_minutes'),
    path('intevia/<uuid:org>/laws/add-policy/', policy_add.add, name='policy_add'),
    path('intevia/<uuid:org>/laws/confirm/', board_confirmation.ask, name='board_confirmation_ask'),
    path('intevia/<uuid:org>/laws/proposed/<slug:reference>/', law_pages.law_proposed, name='law_proposed'),
    path('intevia/<uuid:org>/laws/proposed/<slug:reference>/again/', policy_add.again, name='law_propose_again'),
    path('intevia/<uuid:org>/laws/<uuid:binding>/versions/<int:version_number>/',
         law_pages.law_version, name='organisation_law_version'),
    path('intevia/<uuid:org>/laws/<uuid:binding>/versions/<int:version_number>/check/', record_check.law, name='law_record_check'),
    path('intevia/<uuid:org>/laws/<uuid:binding>/versions/<int:version_number>/flag/', law_flag_pages.flag, name='law_flag'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/support/<uuid:request_uuid>/flagged-law/',
         law_flag_pages.team_law, name='law_flag_team'),
    path('intevia/<uuid:org>/laws/<uuid:binding>/<int:version_number>/revise/',
         policy_pages.revise, name='policy_revise'),
    path('intevia/<uuid:org>/policy-work/<path:reference>/<int:version_number>/',
         policy_pages.receipt, name='policy_draft_receipt'),
    path('intevia/<uuid:org>/circles/create/', circle_birth.create, name='circle_birth'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/', organisation_pages.circle_page, name='circle_page'),
    path('intevia/<uuid:org>/events/plan/', circle_events.page, name='organisation_event_plan'),
    path('intevia/<uuid:org>/events/<uuid:event>/', circle_events.page, name='organisation_event'),
    path('intevia/<uuid:org>/events/<uuid:event>/change/', circle_events.page, {"action": "change"}, name='organisation_event_change'),
    path('intevia/<uuid:org>/events/<uuid:event>/cancel/', circle_events.page, {"action": "cancel"}, name='organisation_event_cancel'),
    path('intevia/<uuid:org>/events/<uuid:event>/calendar.ics', event_calendar.download, name='organisation_event_file'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/events/plan/', circle_events.page, name='circle_event_plan'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/events/<uuid:event>/', circle_events.page, name='circle_event'),
    path('intevia/<uuid:org>/service/', service_pages.organisation, name='service_org'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/results/<uuid:result>/work/',
         service_work_pages.start, name='service_work_start'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/<uuid:project>/lead/', service_work_pages.lead, name='service_work_lead'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/<uuid:project>/activity/', service_work_pages.add, name='service_work_add'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/<uuid:project>/law/<int:question>/', service_work_pages.answer, name='service_work_answer'),
    path('intevia/<uuid:org>/service/activity/new/', service_pages.new_where, {"single": True}, name='service_activity_where'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/activity/new/', service_pages.new_activity, name='service_activity_new'),
    path('intevia/<uuid:org>/service/new/', service_pages.new_where, name='service_new_where'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/new/', service_pages.new, name='service_new'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/<uuid:project>/add/', service_pages.add, name='service_project_add'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/<uuid:project>/correct/', service_pages.correct, name='service_project_correct'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/<uuid:project>/remove/', service_pages.remove, name='service_project_remove'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/support/', support_pages.team, name='support_team'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/support/<uuid:request_uuid>/', support_pages.team_request, name='support_team_request'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/support/<uuid:request_uuid>/look/<slug:page>/', support_pages.look_page, name='support_look_page'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/', service_pages.circle, name='service_circle'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/<uuid:project>/', service_pages.project, name='service_project'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/<uuid:project>/send/', service_pages.send, name='service_project_send'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/service/<uuid:project>/<uuid:activity>/', service_pages.activity, name='service_activity'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/waiting/claim/', coordinator_waiting.claim, name='waiting_claim'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/join/', circle_join.submit, name='circle_join'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/settings/', circle_settings.page, name='circle_settings'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/coordinator/', circle_recovery.coordinator, name='circle_coordinator'),
    path('intevia/<str:org>/offices/<str:office>/laws/<str:binding>/versions/<str:version_number>/adoption/',
         ilc_pages.adoption_act, name='office_adoption_act'),
    path('intevia/<str:org>/offices/<str:office>/ilc/<str:kind>/<str:key>/',
         ilc_pages.office_entry, name='ilc_office_entry'),
    path('intevia/<uuid:org>/offices/<uuid:office>/ilc/<slug:kind>/<uuid:key>/check/', record_check.office_entry, name='ilc_record_check'),
    path('intevia/<uuid:org>/offices/<uuid:office>/election/', election_pages.call, name='election_call'),
    path('intevia/<uuid:org>/offices/<uuid:office>/nominate/', election_nominate.nominate, name='election_nominate'),
    path('intevia/<uuid:org>/offices/<uuid:office>/appointments/<uuid:appointment>/step-down/',
         chair_appointment.step_down, name='chair_step_down'),
    path('intevia/<uuid:org>/offices/<uuid:office>/appointments/<uuid:appointment>/ask-board/',
         chair_end_vote.page, name='chair_end_vote'),
    path('intevia/<uuid:org>/offices/<uuid:office>/holder/', office_holders.entry, name='office_holder'),
    path('intevia/<uuid:org>/offices/<uuid:office>/holder/confirm/', office_holders.confirm, name='office_holder_confirm'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/election/nominate/',
         election_pages.nomination, {"action": "nominate"}, name='election_nominate'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/election/accept/',
         election_pages.nomination, {"action": "accept"}, name='election_accept'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/election/decline/',
         election_pages.nomination, {"action": "decline"}, name='election_decline'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/election/second/',
         election_pages.nomination, {"action": "second"}, name='election_second'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/election/vote/',
         election_pages.nomination, {"action": "vote"}, name='election_vote'),
    path('intevia/<uuid:org>/offices/<uuid:office>/', ui_views.office_page, name='office_page'),
    path('intevia/<uuid:org>/board/seats/offer/', board_seats.offer, name='board_seat_offer_make'),
    path('intevia/<uuid:org>/board/trustees/<int:member>/term/', board_seats.term, name='board_seat_term'),
    path('intevia/<uuid:org>/board/trustees/<int:member>/end/', board_seats.end, name='board_seat_end'),
    path('intevia/<uuid:org>/board/voting-on/', board_seats.open_board, {"step": "voting"}, name='board_voting_on'),
    path('intevia/<uuid:org>/board/open/', board_seats.open_board, {"step": "open"}, name='board_open'),
    path('intevia/<uuid:org>/board/seats/<uuid:offer>/', board_seats.answer, name='board_seat_offer'),
    path('intevia/<uuid:org>/board/seats/<uuid:offer>/confirm/', board_seats.confirm, name='board_seat_confirm'),
    path('intevia/<uuid:org>/discussion/', discussion_pages.discussion_index, name='discussion_index'),
    path('intevia/<uuid:org>/discussion/<members:circle>/', discussion_pages.board_discussion, name='board_discussion'),
    path('intevia/<uuid:org>/discussion/<members:circle>/new/picker/', discussion_picker.picker, name='discussion_start_picker'),
    path('intevia/<uuid:org>/discussion/<members:circle>/topics/<uuid:thread>/reply/picker/', discussion_picker.picker, name='discussion_reply_picker'),
    path('intevia/<uuid:org>/discussion/<members:circle>/topics/<uuid:thread>/posts/<uuid:post>/edit/picker/', discussion_picker.picker, name='discussion_edit_picker'),
    path('intevia/<uuid:org>/discussion/<members:circle>/new/', discussion_forms.start_form, name='discussion_start_form'),
    path('intevia/<uuid:org>/discussion/<members:circle>/start/', discussion_forms.submit, name='discussion_start'),
    path('intevia/<uuid:org>/discussion/<members:circle>/topics/<uuid:thread>/reply/', discussion_forms.submit, name='discussion_reply'),
    path('intevia/<uuid:org>/discussion/<members:circle>/topics/<uuid:thread>/posts/<uuid:post>/edit/', discussion_edit.edit_form, name='discussion_edit_form'),
    path('intevia/<uuid:org>/discussion/<members:circle>/topics/<uuid:thread>/posts/<uuid:post>/edit/save/', discussion_edit.save, name='discussion_edit'),
    path('intevia/<uuid:org>/discussion/members/topics/<uuid:thread>/posts/<uuid:post>/hide/',
         discussion_forms.hide_member_post, name='hide_member_post'),
    path('intevia/<uuid:org>/discussion/<members:circle>/topics/<uuid:thread>/', discussion_pages.discussion_topic, name='discussion_topic'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/', discussion_pages.board_discussion, name='board_discussion'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/new/picker/', discussion_picker.picker, name='discussion_start_picker'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/reply/picker/', discussion_picker.picker, name='discussion_reply_picker'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/posts/<uuid:post>/edit/picker/', discussion_picker.picker, name='discussion_edit_picker'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/new/', discussion_forms.start_form, name='discussion_start_form'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/start/', discussion_forms.submit, name='discussion_start'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/reply/', discussion_forms.submit, name='discussion_reply'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/put-forward/', discussion_vote.submit, {"operation": "INITIATE"}, name='discussion_put_forward'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/prepare/', discussion_vote.submit, {"operation": "PREPARED"}, name='discussion_prepare'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/record-result/', discussion_vote.submit, {"operation": "RECORD_DUE"}, name='discussion_record_result'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/answer/', discussion_vote.submit, {"operation": "ANSWER"}, name='discussion_answer'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/thought/', collective_voice_pages.discussion_thought, name='discussion_thought'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/clarity/', board_clarity.page, name='discussion_clarity'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/clarity/confirm/', discussion_vote.submit, {"operation": "CONFIRM"}, name='discussion_confirm_clarity'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/clarity/question/', discussion_vote.submit, {"operation": "QUESTION"}, name='discussion_clarity_question'),
    *[
        path(f'intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/clarity/{slug}/',
             discussion_vote.submit, {"operation": slug.upper()}, name=f'discussion_clarity_{slug}')
        for slug in ("conflict", "proceed", "extend", "close", "withdraw")
    ],
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/posts/<uuid:post>/versions/<int:version>/',
         discussion_pages.care_version, name='discussion_care_version'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/posts/<uuid:post>/edit/', discussion_edit.edit_form, name='discussion_edit_form'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/posts/<uuid:post>/edit/save/', discussion_edit.save, name='discussion_edit'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/', discussion_pages.discussion_topic, name='discussion_topic'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/results/<uuid:result>/', discussion_pages.discussion_result, name='discussion_result'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/results/<uuid:result>/reasons/', collective_voice_pages.decision_reasons, name='decision_reasons'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/results/<uuid:result>/reasons/<uuid:version>/check/', record_check.voice, name='voice_record_check'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/results/<uuid:result>/look-again/', collective_voice_pages.decision_look_again, name='decision_look_again'),
    path('history/', ui_views.placeholder, {"section": "history"}, name='f0-history'),
    path('you/', ui_views.you, name='f0-you'),
    path('you/emails/', waiting_email.choice, name='waiting_email'),
    path('emails/cancelled-events/stop/', cancelled_event_email_pages.stop_page, name='cancelled_event_email_stop'),
    path('emails/cancelled-events/stop/<str:value>/', cancelled_event_email_pages.stop_page, name='cancelled_event_email_unsubscribe'),
    path('emails/stop/', waiting_email.stop_page, name='waiting_email_stop'),
    # For a mail program's own "unsubscribe". Opening it changes nothing, and only a press or that program's POST stops.
    path('emails/stop/<str:value>/', waiting_email.stop_page, name='waiting_email_unsubscribe'),
    path('you/organisations/<uuid:org>/', organisation_people.mine, name='my_membership'),
    path('education/releases/<uuid:release>/answers/', my_courses.answers, name='course_answers'),
    path('you/courses/<uuid:taking>/', my_courses.course, name='my_course'),
    path('you/courses/<uuid:taking>/session/<int:position>/', my_courses.session, name='my_course_session'),
    path('you/courses/<uuid:taking>/evaluation/', my_courses.evaluation, name='my_course_evaluation'),
    path('you/courses/<uuid:taking>/<slug:action>/', my_courses.change, name='my_course_change'),
    path('removal-decision/', removal_decision.page, name='removal_decision'),
    path('you/support/', support_pages.index, name='support_requests'),
    path('you/service/given/<slug:step>/', my_service.open_given, name='open_given'),
    path('notices/<int:notice>/open/', home_notices.open_notice, name='open_notice'),
    path('you/support/privacy-office/', privacy_office_pages.appointment, name='privacy_office'),
    path('you/support/ask/', support_pages.ask, name='support_ask'),
    path('you/support/remove-my-data/', support_pages.removal, name='support_removal'),
    path('you/support/<uuid:request_uuid>/', support_pages.request_page, name='support_request'),
    path('you/support/<uuid:request_uuid>/let-support-look/', support_pages.look_let, name='support_look_let'),
    path('you/reading-list/', reading.index, name='my_reading_list'),
    path('you/reading-list/add/', reading.add, name='reading_list_add'),
    path('you/reading-list/<uuid:entry>/status/', reading.status, name='reading_status'),
    path('you/reading-list/<uuid:entry>/remove/', reading.remove, name='reading_list_remove'),
    re_path(r'^you/reading-list/.*\Z', reading.unavailable, name='reading_list_unavailable'),
    path('you/study-notes/', notes.index, name='my_study_notes'),
    path('you/study-notes/write/<uuid:key>/v/<int:number>/', notes.write, name='study_note_write'),
    path('you/study-notes/document/<uuid:key>/', notes.grouped, name='document_study_notes'),
    re_path(r'^you/study-notes/(?:document|write)(?:/.*)?\Z', notes.source_missing, name='notes_source_missing'),
    path('you/study-notes/<uuid:note>/', notes.detail, name='study_note'),
    path('you/study-notes/<uuid:note>/edit/', notes.write, name='study_note_edit'),
    path('you/study-notes/<uuid:note>/remove/', notes.remove, name='study_note_remove'),
    re_path(r'^you/study-notes/.*\Z', notes.item_missing, name='note_missing'),
    path('spaces/<str:scope>/<str:domain>/', ui_views.domain, name='f0-domain'),
    path('design/', ui_views.catalogue, name='f0-catalogue'),
    path('', views.shell, name='shell'),
    path('login/', views.product_login, name='login'),
    path('restricted/', views.restricted, name='restricted'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/events/<uuid:event>/change/', circle_events.page,
         {"action": "change"}, name='circle_event_change'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/events/<uuid:event>/cancel/', circle_events.page,
         {"action": "cancel"}, name='circle_event_cancel'),
    path('guest/mine/<int:mine>/', event_guests.page, name='guest_mine'),
    path('guest/', event_guests.page, name='guest_page'),
    path('guest/calendar/', event_guests.page, {"calendar": True}, name='guest_file'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/events/<uuid:event>/guests/', event_guests.manage,
         name='guest_manage'),
    path('events/news/<int:notice>/', circle_events.open_news, name='circle_event_news'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/events/<uuid:event>/calendar.ics', event_calendar.download,
         name='circle_event_file'),
    path('you/hours/', event_hours.hours, name='event_hours'),
    path('intevia/<uuid:org>/settings/clock/', event_hours.convention, name='event_clock'),
    path('events/', views.event_list, name='event-list'),
    path('calendar/list/', views.event_list, {'tab': 'list'}, name='event-calendar-list'),
    path('calendar/plan/', event_month.plan, name='event-calendar-plan'),
    path('events/<str:event_id>/', views.event_detail, name='event-detail'),
    path(
        'events/<str:event_id>/register/',
        views.register_self,
        name='event-register-self',
    ),
    path(
        'events/<str:event_id>/registrations/<str:registration_id>/',
        views.registration_detail,
        name='registration-detail',
    ),
    path(
        'events/<str:event_id>/registration-history/',
        views.registration_history,
        name='registration-history',
    ),
    path(
        'events/<str:event_id>/attendance/',
        views.attendance_detail,
        name='attendance-detail',
    ),
    path(
        'events/<str:event_id>/attendance-history/',
        views.attendance_history,
        name='attendance-history',
    ),
    path('logout/', views.product_logout, name='logout'),
    path('admin/', admin.site.urls),
]
