"""Birthing pages. Linked from nowhere until the whole journey lands."""

from django.urls import path

from . import birth, conceive, constitution_import, constitution_words, continue_birthing, germinate, governing_document

urlpatterns = [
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
