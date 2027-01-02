"""Birthing pages. Home links to the page before step 1, and that page links to step 1."""

from django.urls import path
from core import demo_pages, demo_votes, demo_learning, demo_wait

from . import birth, conceive, constitution_import, constitution_words, continue_birthing, four_paths, germinate, governing_document

urlpatterns = [
    path("demonstration/<uuid:org>/<uuid:circle>/<uuid:thread>/wait/", demo_wait.choose, name="demo-wait"),
    path("demonstration/<uuid:org>/learn/", demo_learning.preference, name="demo-learn"),
    path("birth/<uuid:org>/close/",demo_pages.close,name="demo-close"),
    path("demonstration/<uuid:org>/<uuid:circle>/<uuid:thread>/",demo_votes.press,name="demo-press"),
    path("birth/demonstration/", conceive.conceive, {"demonstration":True}, name="demo-start"),
    path("birth/<uuid:org>/seat/", demo_pages.seat, name="demo-seat"),
    path("birth/before-you-start/", four_paths.four_paths, name="founding-four-paths"),
    path("birth/", conceive.conceive, name="founding-conceive"),
    path("birth/<uuid:org>/", continue_birthing.continue_birthing, name="founding-continue"),
    path("birth/<uuid:org>/birth/", birth.birth, name="founding-birth"),
    path("birth/<uuid:org>/germinate/", germinate.germinate, name="founding-germinate"),
    path("birth/<uuid:org>/constitution/", constitution_import.upload, name="founding-constitution"),
    path("birth/<uuid:org>/constitution/clauses/", constitution_import.clause_list, name="founding-constitution-list"),
    path("birth/<uuid:org>/constitution/clauses/<int:position>/", constitution_import.clause,
         name="founding-constitution-clause"),
    path("birth/<uuid:org>/constitution/clauses/add/", constitution_import.add, name="founding-constitution-add"),
    path("birth/<uuid:org>/constitution/clauses/<int:position>/<slug:do>/", constitution_import.divide,
         name="founding-constitution-divide"),
    path("birth/<uuid:org>/constitution/approve/", constitution_import.approve, name="founding-constitution-approve"),
    path("birth/<uuid:org>/constitution/record/", constitution_words.record_pressed, name="founding-record-constitution"),
    path("birth/<uuid:org>/governing-document/", governing_document.record_document,
         name="founding-record-document"),
]
