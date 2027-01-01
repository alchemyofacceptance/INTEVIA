"""Resolve and check the database approved for one Fly stage."""

import re
from dataclasses import dataclass

PRIVATE = "intevia-test-db.internal"
CA = "/etc/ssl/certs/ca-certificates.crt"
APPROVAL = "INTEVIA_DATABASE_TARGET"
# The one cluster the site opens on. Every restore that Fly makes is a new cluster, with a new ID, and stays shut.
FIRST_HOME = "production:3x9jv028vzp06qp7"
# The site says on its readiness page, open or shut, which database it is joined to. The off-site copy asks it there.
HOME_HEADER = "X-Intevia-Home"
# "check" while a release looks at the site behind the closed page. The hourly stamp and the off-site copy then wait.
MODE_HEADER = "X-Intevia-Mode"
OVERRIDES = ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS", "PGHOST",
             "PGSSLMODE", "PGSSLROOTCERT", "INTEVIA_POSTGRES_TEST_DB", "DATABASE_URL")


@dataclass(frozen=True)
class Target:
    stage: str
    cluster: str

    @property
    def binding(self):
        return self.stage + ":" + (self.cluster or "volume")

    @property
    def host(self):
        return f"direct.{self.cluster}.flympg.net" if self.cluster else PRIVATE

    @property
    def connection(self):
        values = dict(INTEVIA_FLY_STAGE=self.stage, INTEVIA_DATABASE_ENGINE="postgresql",
                      INTEVIA_POSTGRES_DB="intevia", INTEVIA_POSTGRES_PORT="5432",
                      INTEVIA_POSTGRES_HOST=self.host,
                      INTEVIA_POSTGRES_SSLMODE="verify-full" if self.cluster else "disable")
        if self.cluster:
            values["INTEVIA_POSTGRES_SSLROOTCERT"] = CA
        return values

    def check(self, env):
        if any(key in env for key in OVERRIDES):
            raise ValueError("Remove the database connection override.")
        if env.get("INTEVIA_FLY_STAGE") != self.stage:
            raise ValueError("Database target belongs to a different stage.")
        host = env.get("INTEVIA_POSTGRES_HOST", "")
        if host != self.host:
            if host.startswith("pgbouncer.") or "://" in host:
                raise ValueError("Pooled hosts and database URLs are forbidden. Use the direct host.")
            if host.startswith("direct.") and host.endswith(".flympg.net"):
                raise ValueError("Database host does not match the approved cluster.")
            raise ValueError("Database host is not the approved direct endpoint.")
        for key, value in self.connection.items():
            if env.get(key) != value:
                raise ValueError(f"Wrong database setting. Check {key}.")
        if not self.cluster and "INTEVIA_POSTGRES_SSLROOTCERT" in env:
            raise ValueError("Unexpected CA setting on the private test volume.")


def target(stage, binding=None):
    if stage not in ("test", "production"):
        raise ValueError("Unknown database stage.")
    if stage == "test":
        if binding not in (None, "test:volume"):
            raise ValueError(f"Check {APPROVAL}. Test uses only its private volume.")
        return Target(stage, "")
    if not isinstance(binding, str) or not binding.strip():
        raise ValueError(f"Set {APPROVAL} for production.")
    if not binding.startswith("production:"):
        raise ValueError(f"Check {APPROVAL}. Expected the production stage.")
    ident = binding.split(":", 1)[1]
    if not re.fullmatch("[a-z0-9]{8,32}", ident):
        raise ValueError(f"Check {APPROVAL}. Use one cluster ID of 8 to 32 lower-case letters or digits.")
    return Target(stage, ident)


def checked(env):
    result = target(env.get("INTEVIA_FLY_STAGE"), env.get(APPROVAL))
    if env.get("FLY_REGION", "lhr") != "lhr":
        raise ValueError("Wrong database region. Use London.")
    result.check(env)
    return result
