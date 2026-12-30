"""Issued R alpha evidence identities. These pins establish integrity, not login identity."""

CANONICAL_ROOT = "intevia-root-lo"
SCOPE = "DISPOSABLE_ALPHA"
PRINCIPAL_NAMESPACE = "INTEVIA_RESERVED_GENESIS_AUTHORITY_V1"
PRINCIPAL_SOURCE = "urn:intevia:governed-source:reserved-genesis:human-governor:carmian-owen:intevia-v1.0"
PRINCIPAL_SHA256 = '57a247b376dfff11834ba8521ed66589a02b2cbf3c45e04bfc6f3738ea7367d7'
DESIGNATION_SHA256 = 'd1fbe0010f4d52e7fa562ad70000fc2076cb33b67336812ff718fb930d3ee831'
ADOPTION_SHA256 = '3544c14ac5f2ec8083b6bad2666afb062a907f73e578aaf84ada37e929f3beb9'
# One issued invocation for each site: stage -> (scope, file name under core/root_invocations,
# SHA-256 of that file's bytes). Founding with an existing account stays
# shut on a site until the Human Governor's invocation for a site is pinned here and the database rule is
# given the same scope and digest (public.r_genesis_site_instruction, migration 0242).
# Pinning one is a change of its own: core/root_invocations/HOW_TO_PIN.md.
# The scope of the founding rehearsed on the Alpha on one PC (ruling WW1). Its instruction is pinned like a
# site's, under the stage "pc"; the set-up for demonstrations knows such a founding by this scope.
PC_SCOPE = "PC_ALPHA_REHEARSAL"
# The PC's instruction was issued on 24 December 2026 (capture XB1) and is given to the database by migration
# 0243, for a PC's own Alpha database alone. The test site is pinned by 0305; Alpha production is pinned by 0348.
SITE_INVOCATIONS = {
    "production": ("ALPHA_PRODUCTION_FOUNDING", "production.txt", "0206d1e0817d00a15a00e4ef9d92bc332201919720f9c53faf4d0482ad97b708"),
    "pc": (PC_SCOPE, "pc.txt", "7b2d28a54f7590195e18c61aebfe90455cb7de84c7cdb989f7809123b36e541a"),
    "test": ("TEST_SITE_FOUNDING", "test.txt", "3947777bbb18e5ce9c87d6f1ff27e386f8b8ca68438156a5a5abfd7ede84eb4e"),
}
# Human Governor's purpose texts, pinned exactly as supplied in direction 638.
SITE_PURPOSES = {
    "test": ("test-purpose.txt", "0c824913b846e76acfa4b7c8ae32a8a20e059853632539a18978ccc4a85e711e"),
    "production": ("production-purpose.txt", "0c824913b846e76acfa4b7c8ae32a8a20e059853632539a18978ccc4a85e711e"),
}
# The name the PC's own instruction carries on its "Site:" line. No Fly application has this name.
PC_SITE = "intevia-alpha-on-this-pc"

RESERVED = ("INTEVIA_FOUNDER_STEWARD", "INTEVIA_STEWARD", "INTEVIA_GUIDING_STEWARD",
            "INTEVIA_EMERGENCY_STEWARD", "INTEVIA_PRIVACY_COORDINATOR")
FOUNDER_OFFICES = ("INTEVIA_FOUNDER_STEWARD", "INTEVIA_PRIVACY_COORDINATOR", "COORDINATOR")
SUCCESSOR_OFFICES = ("INTEVIA_GUIDING_STEWARD", "INTEVIA_EMERGENCY_STEWARD")
