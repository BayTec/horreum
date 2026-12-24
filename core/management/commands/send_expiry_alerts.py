from django.core.management.base import BaseCommand

from core.notifications import run_expiration_notifications


class Command(BaseCommand):
    help = "Check expiring and expired stock lots and send configured notifications."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Ignore enabled toggle, check hour, daily guard, and cooldown.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Evaluate alerts without sending messages or updating history.",
        )
        parser.add_argument(
            "--channel",
            action="append",
            choices=["ntfy", "webhook", "email"],
            help="Restrict dispatch to specific channel(s).",
        )

    def handle(self, *args, **options):
        outcome = run_expiration_notifications(
            force=options["force"],
            dry_run=options["dry_run"],
            channels=options.get("channel") or None,
        )
        if outcome["skipped"]:
            self.stdout.write(f"Skipped ({outcome['reason']}) [{outcome['local_date']} {outcome['timezone']}]")
            return

        for entry in outcome["results"]:
            line = f"{entry['channel']}: {entry['status']} ({entry['lot_count']} lot(s)) — {entry['summary']}"
            if entry.get("error"):
                line = f"{line} [{entry['error']}]"
                self.stderr.write(line)
            else:
                self.stdout.write(line)
