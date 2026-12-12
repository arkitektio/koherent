"""Purge every trashing older than the retention window."""

import datetime
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandParser

from koherent.trash import purge_expired


class Command(BaseCommand):
    """``purge_trash [--days N]``; N defaults to ``KOHERENT_TRASH_DAYS`` (30)."""

    help = "Purge every trashing older than the retention window"

    def add_arguments(self, parser: CommandParser) -> None:
        """``--days``."""
        parser.add_argument(
            "--days",
            type=float,
            default=getattr(settings, "KOHERENT_TRASH_DAYS", 30),
            help="Purge what was trashed longer ago than this many days",
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 -- Django's command signature
        """Purge and say how many went."""
        purged = purge_expired(datetime.timedelta(days=options["days"]))
        self.stdout.write(f"purged {purged} trashings")
