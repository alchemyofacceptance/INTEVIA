"""Identify adopted Library editions and their permanent addresses."""

from hashlib import sha256
from uuid import UUID, uuid5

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


SUPPORT = UUID("2994d81e-0165-48d7-909c-654f24f56e06")
GLOSSARY = UUID("ece08d39-bfb3-4b1b-a33e-c6ac6a69c958")
RELEASE = "699"
RELEASE_PAGES = {
    INDEX: ("How INTEVIA works", "HOW_INTEVIA_WORKS_v1_1.md",
        "9c747aa3ea92e41f83a534a6dae07911dbf8fd9ae99cbe31e4e65e8d228b3c54"),
    LIBRARY: ("How the Library works", "HOW_THE_LIBRARY_WORKS_v1_1.md",
        "7037cebadcbc4062c731417f8bcbcd81ae789d9d1540011b596b08562dc99c5f"),
    SCRIPTS: ("Turning scripts on", "TURNING_SCRIPTS_ON_v1_1.md",
        "d278fb35baf407723888f12d996882632684627a158c83ca1436bcf6cf7a813b"),
    TWO_FACTOR: ("How to set up two-factor authentication", "HOW_TO_SET_UP_TWO_FACTOR_AUTHENTICATION_v1_1.md",
        "61a8cdce08dafecabc5ab474f6006f05013ae24188e2a57999bd200bebcfa2d4"),
    SUPPORT: ("When a record does not match", "WHEN_A_RECORD_DOES_NOT_MATCH_v1_0.md",
        "5ac4669b34a2ec75bceb334ab330c99e5297826884a360c0224add73bf47fff2"),
    GLOSSARY: ("Glossary", "GLOSSARY_v1_0.md",
        "13cf00ba79ecd4081f31b488bd6207fc0787bef71895c6052ebfe359d0bc238d"),
}
RELEASE_ORDER = (LIBRARY, SCRIPTS, TWO_FACTOR, SUPPORT, GLOSSARY, INDEX)
SUPPORT_PAGES = (SUPPORT, GLOSSARY)
LINKS = {
    INDEX: { "../public/GLOSSARY.md": GLOSSARY,
             "HOW_THE_LIBRARY_WORKS_v1_1.md": LIBRARY,
             "TURNING_SCRIPTS_ON_v1_1.md": SCRIPTS,
             "HOW_TO_SET_UP_TWO_FACTOR_AUTHENTICATION_v1_1.md": TWO_FACTOR,
             "WHEN_A_RECORD_DOES_NOT_MATCH_v1_0.md": SUPPORT},
    LIBRARY: {"../public/GLOSSARY.md": GLOSSARY},
    SUPPORT: {"GLOSSARY_v1_0.md": GLOSSARY},
    GLOSSARY: {"WHEN_A_RECORD_DOES_NOT_MATCH_v1_0.md": SUPPORT},
}


def release_operation(key):
    return uuid5(key, "INTEVIA-guide-edition-" + RELEASE)


def approved_page(key, source):
    digest = sha256(source.encode("utf-8")).hexdigest()
    for catalogue in (RELEASE_PAGES, PAGES):
        page = catalogue.get(key)
        if page and page[2] == digest:
            return page
    return None


def index_links(key, source):
    if key in RELEASE_PAGES and approved_page(key, source) == RELEASE_PAGES[key]:
        for path, target in LINKS.get(key, {}).items():
            source = source.replace(f"]({path})", f"]({reverse('library_document', args=[target])})")
        return source
    if key != INDEX or approved_page(key, source) != PAGES[INDEX]:
        return source
    links = [f"- [{PAGES[child][0]}]({reverse('library_document', args=[child])})" for child in (LIBRARY, SCRIPTS, TWO_FACTOR)]
    return source.replace("- [How the Library works](#)", "\n".join(links))
