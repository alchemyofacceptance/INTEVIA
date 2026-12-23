"""Issued R alpha evidence identities. These pins establish integrity, not login identity."""

CANONICAL_ROOT = "intevia-root-lo"
SCOPE = "DISPOSABLE_ALPHA"
PRINCIPAL_NAMESPACE = "INTEVIA_RESERVED_GENESIS_AUTHORITY_V1"
PRINCIPAL_SOURCE = "urn:intevia:governed-source:reserved-genesis:human-governor:carmian-owen:intevia-v1.0"
PRINCIPAL_SHA256 = '57a247b376dfff11834ba8521ed66589a02b2cbf3c45e04bfc6f3738ea7367d7'
DESIGNATION_SHA256 = 'd1fbe0010f4d52e7fa562ad70000fc2076cb33b67336812ff718fb930d3ee831'
ADOPTION_SHA256 = '3544c14ac5f2ec8083b6bad2666afb062a907f73e578aaf84ada37e929f3beb9'
# One issued invocation for each site: stage -> (scope, file name under core/root_invocations,
# SHA-256 of that file's bytes). None has been issued. Founding with an existing account stays
# shut until the Human Governor's invocation for a site is pinned here and the database rule is
# given the same scope.
SITE_INVOCATIONS = {}

RESERVED = ("INTEVIA_FOUNDER_STEWARD", "INTEVIA_STEWARD", "INTEVIA_GUIDING_STEWARD",
            "INTEVIA_EMERGENCY_STEWARD", "INTEVIA_PRIVACY_COORDINATOR")
FOUNDER_OFFICES = ("INTEVIA_FOUNDER_STEWARD", "INTEVIA_PRIVACY_COORDINATOR", "COORDINATOR")
SUCCESSOR_OFFICES = ("INTEVIA_GUIDING_STEWARD", "INTEVIA_EMERGENCY_STEWARD")
