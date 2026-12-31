from time import sleep

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from src.intevia.services.timed_events_cq import wake_meetings
from src.intevia.services.collective_voice import sweep_thoughts


class Command(BaseCommand):
    help = "Check due Board meetings on the INTEVIA clock without a website request."

    def add_arguments(self, parser):
        parser.add_argument("--watch", action="store_true", help="Repeat until stopped.")

    def handle(self, *args, **options):
        while True:
            count = wake_meetings()
            sweep_thoughts()
            from core.guest_delivery import sweep
            sweep()
            if count or not options["watch"]:
                self.stdout.write(f"Meeting events recorded: {count}")
            if not options["watch"]:
                return
            close_old_connections()
            sleep(30)
