"""Collect assets without importing deployment secrets or opening a database."""

from pathlib import Path
from secrets import token_urlsafe

import django
from django.conf import settings
from django.core.management import call_command

assets = [Path(django.__file__).parent / "contrib/admin/static", Path("core/static")]
if Path("email_foundation/static").is_dir():
    assets.append(Path("email_foundation/static"))
settings.configure(
    SECRET_KEY=token_urlsafe(64),
    STATIC_URL="/static/",
    STATIC_ROOT=Path.cwd() / "static-collected",
    INSTALLED_APPS=["django.contrib.staticfiles"],
    STATICFILES_DIRS=assets,
)
django.setup()
call_command("collectstatic", interactive=False, verbosity=0)
