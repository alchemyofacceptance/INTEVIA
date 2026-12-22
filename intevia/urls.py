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
from django.urls import path, re_path

from core import education_pages as education
from core import library_pages, reading_list_pages as reading, study_note_pages as notes
from core import application_personal
from core import application_office
from core import application_case
from core import application_decision
from core import application_settings
from core import application_entry, glossary, ilc_pages, policy_pages, policy_suggestions, bundle_pages, independent_pages
from core import circle_birth, circle_join, discussion_edit, discussion_forms, discussion_pages, discussion_vote, law_pages, organisation_assistance, organisation_pages, views, ui_views

urlpatterns = [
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
    path('intevia/<uuid:org>/', organisation_pages.home, name='organisation_home'),
    path('intevia/<uuid:org>/coordinator/', organisation_pages.organisation_recovery, name='organisation_recovery'),
    path('intevia/<uuid:org>/leave/', organisation_pages.organisation_leave, name='organisation_leave'),
    path('intevia/<uuid:org>/settings/', organisation_pages.organisation_settings, name='organisation_settings'),
    path('intevia/<uuid:org>/settings/assistance/', organisation_assistance.change_assistance, name='organisation_assistance_change'),
    path('education/', education.screen, name='education_home'),
    path('intevia/<uuid:org>/education/', education.screen, name='education_org'),
    path('intevia/<uuid:org>/education/picker/', education.picker, name='education_picker'),
    path('intevia/<uuid:org>/education/<slug:task>/', education.screen, name='education_task'),
    path('library/', library_pages.entry, name='library_entry'),
    path('documents/<uuid:document_key>/', library_pages.document, name='library_document'),
    path('documents/<uuid:document_key>/v/<int:version_number>/', library_pages.document,
         name='library_document_version'),
    re_path(r'^documents(?:/.*)?\Z', library_pages.document, name='library_unavailable'),
    path('intevia/<uuid:org>/library/<uuid:document_key>/review/', library_pages.review, name='library_document_review'),
    path('intevia/<uuid:org>/library/<uuid:document_key>/edit/<int:version_number>/', library_pages.edit, name='library_document_edit'),
    path('intevia/<uuid:org>/library/add/', library_pages.add, name='library_document_add'),
    path('intevia/<uuid:org>/library/', library_pages.home, name='organisation_library'),
    path('intevia/<uuid:org>/laws/', law_pages.law_list, name='organisation_laws'),
    path('intevia/<uuid:org>/laws/<uuid:binding>/versions/<int:version_number>/',
         law_pages.law_version, name='organisation_law_version'),
    path('intevia/<uuid:org>/laws/<uuid:binding>/<int:version_number>/revise/',
         policy_pages.revise, name='policy_revise'),
    path('intevia/<uuid:org>/policy-work/<path:reference>/<int:version_number>/',
         policy_pages.receipt, name='policy_draft_receipt'),
    path('intevia/<uuid:org>/circles/create/', circle_birth.create, name='circle_birth'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/', organisation_pages.circle_page, name='circle_page'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/join/', circle_join.submit, name='circle_join'),
    path('intevia/<str:org>/offices/<str:office>/laws/<str:binding>/versions/<str:version_number>/adoption/',
         ilc_pages.adoption_act, name='office_adoption_act'),
    path('intevia/<str:org>/offices/<str:office>/ilc/<str:kind>/<str:key>/',
         ilc_pages.office_entry, name='ilc_office_entry'),
    path('intevia/<uuid:org>/offices/<uuid:office>/', ui_views.office_page, name='office_page'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/', discussion_pages.board_discussion, name='board_discussion'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/new/', discussion_forms.start_form, name='discussion_start_form'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/start/', discussion_forms.submit, name='discussion_start'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/reply/', discussion_forms.submit, name='discussion_reply'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/put-forward/', discussion_vote.submit, {"operation": "INITIATE"}, name='discussion_put_forward'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/prepare/', discussion_vote.submit, {"operation": "PREPARED"}, name='discussion_prepare'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/record-result/', discussion_vote.submit, {"operation": "RECORD_DUE"}, name='discussion_record_result'),
    path('intevia/<uuid:org>/circles/<uuid:circle>/discussion/topics/<uuid:thread>/answer/', discussion_vote.submit, {"operation": "ANSWER"}, name='discussion_answer'),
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
    path('history/', ui_views.placeholder, {"section": "history"}, name='f0-history'),
    path('you/', ui_views.you, name='f0-you'),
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
    path('events/', views.event_list, name='event-list'),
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

# Register no operator route in the ordinary/production URL configuration.
from django.conf import settings  # noqa: E402

if (settings.SETTINGS_MODULE in {"intevia.peek_settings", "intevia.email_local_settings",
                                 "intevia.alpha_settings"}
        and settings.DEBUG and settings.INTEVIA_EMAIL_OUTBOX_PAGE):
    from email_foundation.views import outbox
    urlpatterns += [path("development/email-outbox/", outbox, name="ema-outbox")]
