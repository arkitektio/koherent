from typing import ClassVar

from authentikate.models import Client
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import models


class Task(models.Model):
    """A verified provenance task under which changes were made.

    One row per task, created lazily the first time a change happens
    under it (see `koherent.utils.get_or_create_task`). The data comes from a
    signature-verified provenance token (`authentikate.provenance.ProvenanceToken`)
    that AuthentikateExtension attached to the request.
    """

    task_id = models.CharField(
        max_length=1000, unique=True, help_text="This task id (provenance tsk)."
    )
    parent_task_id = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        help_text="The immediate parent task id, if any.",
    )
    root_task_id = models.CharField(
        max_length=1000,
        db_index=True,
        help_text="The root task id of the whole causal tree (the workflow).",
    )
    assigner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tasks",
        help_text="The root human causer (resolved from the rcb claim).",
    )
    assigner_sub = models.CharField(
        max_length=1000, help_text="The raw root human causer sub (rcb claim)."
    )
    caller_sub = models.CharField(
        max_length=1000, help_text="The immediate causer of this hop (sub claim)."
    )
    agent_sub = models.CharField(
        max_length=1000, help_text="The executing agent user sub (act.sub claim)."
    )
    agent_client_id = models.CharField(
        max_length=1000,
        help_text="The executing agent OAuth client id (act.cid claim).",
    )
    issuer = models.CharField(
        max_length=1000, help_text="The provenance issuer id (iss claim)."
    )
    token_id = models.CharField(
        max_length=1000,
        unique=True,
        help_text="The unique single-use token id (jti claim).",
    )
    args_hash = models.CharField(
        max_length=1000, help_text="The SHA-256 of the canonicalized args (ahs claim)."
    )
    args_hash_algorithm = models.CharField(
        max_length=200,
        help_text="The args canonicalization algorithm/version (aha claim).",
    )
    args = models.JSONField(
        null=True,
        blank=True,
        help_text="The args the task ran with, as signed (arg claim, checked against ahs). Null when the token did not carry them: an older issuer, or args too large.",
    )
    action_id = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        help_text="The id of the action that ran, on the issuing rekuest (aid claim). Null for tokens from an older issuer.",
    )
    action_hash = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        db_index=True,
        help_text="The action's hash: the same function on any rekuest instance (ach claim). Null for tokens from an older issuer.",
    )
    action_name = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        help_text="The action's name when the task was assigned (anm claim). Null for tokens from an older issuer.",
    )
    organization = models.ForeignKey(
        "authentikate.Organization",
        on_delete=models.CASCADE,
        related_name="tasks",
        help_text="The organization the task ran in",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        """A human readable representation of the task, useful in admin and debugging."""
        return f"Task {self.task_id}"


class ProvenanceEntryModel(models.Model):
    """
    Abstract base mixed into every history model, attributing each change
    to the client and (when present) the task it happened under.
    """

    client = models.ForeignKey(Client, on_delete=models.SET_NULL, null=True, blank=True)
    task = models.ForeignKey(
        Task,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The task during which the change occurred, if any",
    )

    class Meta:
        """This is an abstract base model, not a real table. It provides common fields and behavior for all history models."""

        abstract = True
        ordering = ["-history_date"]  # noqa: RUF012 -- Django Meta, read not mutated


class Trash(models.Model):
    """One trashing: the row it was asked for, what went with it, and who did it.

    Its rows point at it (``Trashable.trash``); restoring or purging it ends it.
    """

    organization = models.ForeignKey(
        "authentikate.Organization",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        help_text="The organization it was trashed in",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who trashed it",
    )
    client = models.ForeignKey(
        Client,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The app it was trashed with",
    )
    task = models.ForeignKey(
        Task,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The task it was trashed under, if any",
    )
    root_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        related_name="+",
        help_text="The model of the row that was trashed",
    )
    root_id = models.CharField(
        max_length=255, help_text="The id of the row that was trashed"
    )
    contents = models.JSONField(
        default=dict,
        help_text="How many rows of each model went with it: {'app.Model': 3}",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects: ClassVar[models.Manager]

    class Meta:
        """Newest first."""

        ordering = ["-created_at"]  # noqa: RUF012 -- Django Meta, read not mutated

    def __str__(self) -> str:
        """``Trash 4: testing_module.Box 12``."""
        return f"Trash {self.pk}: {self.root_id}"


class Archive(models.Model):
    """One archiving: the row it was asked for, what went with it, who did it, and who ended it.

    Its rows point at it (``Archivable.archive``) while archived. Unarchiving keeps it, stamped.
    """

    organization = models.ForeignKey(
        "authentikate.Organization",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        help_text="The organization it was archived in",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who archived it",
    )
    client = models.ForeignKey(
        Client,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The app it was archived with",
    )
    task = models.ForeignKey(
        Task,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The task it was archived under, if any",
    )
    root_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        related_name="+",
        help_text="The model of the row that was archived",
    )
    root_id = models.CharField(
        max_length=255, help_text="The id of the row that was archived"
    )
    reason = models.TextField(blank=True, default="", help_text="Why it was archived")
    contents = models.JSONField(
        default=dict,
        help_text="How many rows of each model went with it: {'app.Model': 3}",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    unarchived_at = models.DateTimeField(
        null=True, blank=True, help_text="When it was unarchived; null while it holds"
    )
    unarchived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who unarchived it",
    )
    unarchived_client = models.ForeignKey(
        Client,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The app it was unarchived with",
    )

    objects: ClassVar[models.Manager]

    class Meta:
        """Newest first."""

        ordering = ["-created_at"]  # noqa: RUF012 -- Django Meta, read not mutated

    def __str__(self) -> str:
        """``Archive 4: 12``."""
        return f"Archive {self.pk}: {self.root_id}"


from .signals import add_history_app

__all__ = [
    "Archive",
    "ProvenanceEntryModel",
    "Task",
    "Trash",
    "add_history_app",
]
