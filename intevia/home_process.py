"""Start the website in a second home, behind that home's own proxy: python -m intevia.home_process."""
from ipaddress import ip_address, ip_network
import logging
import os
import re

log = logging.getLogger("intevia.home")
NOT_NAMED = (b"INTEVIA is not open here yet.\n\nThe proxy in front of it does not say who is asking.\n\n"
             b"Nothing was read and nothing was changed.\n\n"
             b"Whoever runs this site: set X-Forwarded-For and X-Forwarded-Proto at the proxy.\n")
NOT_THIS_WAY = (b"This is not the way in to INTEVIA.\n\nThis request did not come through the service that stands in front of this site.\n\n"
                b"Nothing was read and nothing was changed.\n\n"
                b"If you came here by the site's own name, whoever runs it must check INTEVIA_OUTER_PROXIES.\n")


def proxies():
    # How many proxies stand in front, one unless the home says otherwise. Each adds one address to
    # X-Forwarded-For, and the visitor's own is counted from the right. That holds only for a visitor who came through
    # every one of them. With two or three, one who goes straight to the home's own proxy would choose the address that
    # is counted. outer() is how that is seen here. The home's proxy must still accept the outer one alone.
    value = os.environ.get("INTEVIA_PROXIES", "1")
    if value not in {"1", "2", "3"}:
        raise SystemExit("INTEVIA did not start. Check INTEVIA_PROXIES. Give the number of proxies in front: 1, 2 or 3.")
    return int(value)


def outer():
    # The addresses the outer proxies come from, as their own service publishes them. The home's proxy writes the address
    # of whoever came to it last in X-Forwarded-For, and nobody who comes to it can change that. So a visitor who
    # went past the outer proxy is seen by it, and is shown nothing.
    given = [part.strip() for part in os.environ.get("INTEVIA_OUTER_PROXIES", "").split(",") if part.strip()]
    if proxies() == 1:
        if given:
            raise SystemExit("INTEVIA did not start. Check INTEVIA_OUTER_PROXIES. It is for two or three proxies: set INTEVIA_PROXIES too, or leave both out.")
        return ()
    try:
        networks = tuple(ip_network(part) for part in given)
    except ValueError:
        networks = ()
    if not networks or any(network.prefixlen < (8 if network.version == 4 else 16) for network in networks):
        raise SystemExit("INTEVIA did not start. Check INTEVIA_OUTER_PROXIES. With two or three proxies, give the addresses the outer "
                         "service publishes, with commas, such as 192.0.2.0/24. Without them anyone could choose the address that the sign-in limits count.")
    return networks


def _from(networks, written):
    # Whether an address, as a proxy writes it (some add a port, or brackets), is in one of these networks.
    bare = re.sub(r"^\[(.*)\](:\d+)?$|^([\d.]+):\d+$", lambda m: m[1] or m[3], written.strip().strip('"'))
    try:
        address = ip_address(bare)
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return any(address in network for network in networks)


def named(application, host=None):
    # The sign-in limits count attempts by the visitor's address. Behind a proxy that does not name the visitor
    # everyone would share one address, and a few wrong passwords from anyone would hold everyone off. So such a
    # site shows no page at all, and the fault is seen before the site is opened. A request that does not come
    # through the proxy has neither header and is answered as Django answers it.
    # The home's own health check cannot always send a header or a host name. /_ready alone is answered without them: it
    # says ready or not, and shows nothing of the site.
    count, networks = proxies(), outer()

    def refuse(start_response, status, words):
        start_response(status, [("Content-Type", "text/plain; charset=utf-8"), ("Cache-Control", "private, no-store")])
        return [words]

    def checked(environ, start_response):
        if host and environ.get("PATH_INFO") == "/_ready":
            return application({**environ, "HTTP_HOST": host, "HTTP_X_FORWARDED_PROTO": "https"}, start_response)
        given = [part for part in environ.get("HTTP_X_FORWARDED_FOR", "").split(",") if part.strip()]
        if environ.get("HTTP_X_FORWARDED_PROTO") and len(given) < count:
            log.error("The proxy named %d of %d addresses. No page was shown.", len(given), count)
            return refuse(start_response, "503 Service Unavailable", NOT_NAMED)
        if networks and given and not all(_from(networks, part) for part in given[1 - count:]):
            log.warning("A request came past the outer proxy. No page was shown. If visitors see this, check INTEVIA_OUTER_PROXIES.")
            return refuse(start_response, "403 Forbidden", NOT_THIS_WAY)
        return application(environ, start_response)
    return checked


def serving():
    # Waitress takes away the headers of a proxy it was not told to trust. Told, it reads the visitor's address
    # and https from them itself. The container must therefore be reachable through the proxy alone.
    return dict(host="0.0.0.0", port=8080, threads=4, expose_tracebacks=False, trusted_proxy="*",
                trusted_proxy_count=proxies(), trusted_proxy_headers="x-forwarded-for x-forwarded-proto")


def ready(leaves):
    # What the first home's readiness asks, asked before the first page: PostgreSQL 17, a login that owns nothing and has
    # no wider power, its rights on every table, this image's migrations, and whatever is added there later. Release 3 asks
    # there first whether this database is a copy: a copy does not start here, and no command opens it. The site also
    # answers /_ready for the home's own check.
    from django.conf import settings
    from django.test import RequestFactory
    from intevia.fly_health import Readiness
    from intevia.fly_process import schema_evidence

    os.environ["T1_SCHEMA"] = schema_evidence(leaves)
    answer = Readiness(None)(RequestFactory().get("/_ready", headers={"host": settings.ALLOWED_HOSTS[0]}))
    if answer.status_code != 200:
        raise SystemExit("INTEVIA did not start. The database did not pass its checks. The line above says which one.")


def checked_leaves(executor, connection):
    """Require a consistent applied history as well as the expected migration tips."""
    from django.db.migrations.exceptions import InconsistentMigrationHistory

    try:
        executor.loader.check_consistent_history(connection)
    except InconsistentMigrationHistory:
        raise SystemExit("INTEVIA did not start. The migration history is inconsistent. Check the copy and the image.") from None
    # Django ignores unknown applied migrations when checking consistency. A newer
    # database can therefore have an empty forward plan for an older image.
    loader = executor.loader
    known = set(loader.disk_migrations)
    for replacement in loader.replacements.values():
        known.update(replacement.replaces)
    if set(loader.applied_migrations) - known:
        raise SystemExit("INTEVIA did not start. The database records migrations outside this image. Check the copy and the image.")
    leaves = loader.graph.leaf_nodes()
    if executor.migration_plan(leaves):
        raise SystemExit("INTEVIA did not start. The database is behind this image. Check the copy and the image.")
    return leaves


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "intevia.home_settings"  # The image names the first home's settings.
    from django.conf import settings as site
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from waitress import serve

    settings = serving()
    outer()  # A door that cannot be watched stops the start, before the database is asked anything.
    from intevia.wsgi import application
    try:
        ready(checked_leaves(MigrationExecutor(connection), connection))
    finally:
        connection.close()
    serve(named(application, site.ALLOWED_HOSTS[0]), **settings)


if __name__ == "__main__":
    main()
