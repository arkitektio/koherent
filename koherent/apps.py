from django.apps import AppConfig


class KoherentConfig(AppConfig):
    """Koherent AppConfig."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "koherent"

    def ready(self) -> None:
        """Register the trash and archive checks; refuse deleting archived rows, cascades too."""
        from django.db.models.signals import pre_delete

        from koherent import checks  # noqa: F401 -- registers on import
        from koherent.archive import refuse_deleting

        pre_delete.connect(refuse_deleting, dispatch_uid="koherent.refuse_deleting")
