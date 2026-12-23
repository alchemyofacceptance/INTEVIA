"""Identify the four adopted Library pages and their permanent addresses."""

from hashlib import sha256
from uuid import UUID

from django.urls import reverse


INDEX = UUID("799ae589-24fb-4419-b383-999c4f9f338a")
LIBRARY = UUID("f72cab24-3abc-4b88-9f70-77b124282db4")
SCRIPTS = UUID("f065e9ed-5bff-43f9-ad76-4153402403eb")
TWO_FACTOR = UUID("93a139db-7d4e-4159-9235-7e8278fa7621")

PAGES = {
    INDEX: ("How INTEVIA works", "HOW_INTEVIA_WORKS_v1_0.md",
          "292aed377c5006462155d10e4694506d597b723acd843f738db24058101fc836"),
    LIBRARY: ("How the Library works", "HOW_THE_LIBRARY_WORKS_v1_0.md",
          "111a27455b4e02a38c5f12244050980baa2f25ff30c275c9f7fe2d4bf98f6b98"),
    SCRIPTS: ("Turning scripts on", "TURNING_SCRIPTS_ON_v1_0.md",
          "a569b4f2552d787728945beb52f643d064091165f4f6a8cfc50b2dac2f1a300e"),
    TWO_FACTOR: ("How to set up two-factor authentication", "HOW_TO_SET_UP_TWO_FACTOR_AUTHENTICATION_v1_0.md",
          "b6b678de440fae97acb3270780869bc2313c505d64e1ddfa4e5b1dedfa56fae2"),
}


def index_links(key, source):
    if key != INDEX or sha256(source.encode("utf-8")).hexdigest() != PAGES[INDEX][2]:
        return source
    links = [f"- [{PAGES[child][0]}]({reverse('library_document', args=[child])})" for child in (LIBRARY, SCRIPTS, TWO_FACTOR)]
    return source.replace("- [How the Library works](#)", "\n".join(links))
