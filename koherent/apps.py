from django.apps import AppConfig


class KoherentConfig(AppConfig):
    """Koherent AppConfig."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "koherent"

    def ready(self) -> None:
        """Register the trash checks."""
        from koherent import checks  # noqa: F401 -- registers on import
