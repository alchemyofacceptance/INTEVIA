"""Birthing pages. Linked from nowhere until the whole journey lands."""

from django.urls import path

from . import birth, conceive, continue_birthing, germinate, governing_document

urlpatterns = [
    path("birth/", conceive.conceive, name="founding-conceive"),
    path("birth/<uuid:org>/", continue_birthing.continue_birthing, name="founding-continue"),
    path("birth/<uuid:org>/birth/", birth.birth, name="founding-birth"),
    path("birth/<uuid:org>/germinate/", germinate.germinate, name="founding-germinate"),
    path("birth/<uuid:org>/governing-document/", governing_document.record_document,
         name="founding-record-document"),
]
