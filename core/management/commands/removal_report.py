"""Print the report for one request to remove a person's data. It reads and changes nothing."""
from django.core.management.base import BaseCommand, CommandError

from core import models, removal


class Command(BaseCommand):
    help = "Print what INTEVIA holds on the person who made a removal request, and what the press would do."

    def add_arguments(self, parser):
        """Take one argument, the request's number."""
        parser.add_argument("number", help="The request's number, such as 4QJ7-M2XB.")

    def handle(self, *args, number, **options):
        """Print the request's state and the report on the person who sent it. CommandError where no request to
        remove personal data has that number, or it has no sender. Spaces round the number and small letters are
        accepted."""
        request = models.SupportRequest.objects.filter(
            number=number.strip().upper(), kind=models.SupportRequest.Kind.REMOVAL).select_related("sender").first()
        if request is None or request.sender is None:
            raise CommandError("There is no request to remove personal data with that number.")
        self.stdout.write(f"Request {request.number}: {removal.NAMES[removal.state(request)]}")
        for line in removal.printed(removal.report(request.sender)):
            self.stdout.write(line)
