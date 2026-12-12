"""Archive: rows kept, read-only, out of the way, until explicitly unarchived.

A model opts in with :class:`Archivable` and a ``ProvenanceField`` (:mod:`koherent.checks`).
:func:`archive` marks the rows a service names with one :class:`~koherent.models.Archive`;
:func:`unarchive` clears them and stamps the archive with who did it. Every mark is a history
row, reasoned :data:`ARCHIVE_REASON` or :data:`UNARCHIVE_REASON`.

Unlike the trash, nothing is hidden by the managers: an archived row is still read by id and
through relations. Lists leave it out with ``archive__isnull=True``. ``save()``, a delete (a
cascade too) and a trashing refuse it; a queryset ``update()`` does not see the guard.
"""

from collections.abc import Iterable

from authentikate.vars import get_client, get_organization, get_user
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.dispatch import Signal
from django.utils import timezone

from koherent.models import Archive
from koherent.trash import _atomic, _label, _mark
from koherent.utils import get_or_create_task

#: The change reason of the history row an archiving writes.
ARCHIVE_REASON = "koherent:archive"
#: The change reason of the history row an unarchiving writes.
UNARCHIVE_REASON = "koherent:unarchive"

#: Per model, inside the transaction: ``sender`` the model, ``archive``, ``rows``.
#: Sent once its rows are archived.
post_archive = Signal()
#: Sent once its rows are unarchived.
post_unarchive = Signal()


class ArchivedError(PermissionError):
    """A write to an archived row: unarchive it first."""


class Archivable(models.Model):
    """A model whose rows can be archived: kept, read-only, until unarchived."""

    archive = models.ForeignKey(
        "koherent.Archive",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="The archiving that holds it; null while it is active",
    )

    class Meta:
        """Abstract."""

        abstract = True

    def _refuse(self, doing: str) -> None:
        # The database decides: an instance read before the archiving still says it is active.
        archived = self.archive_id is not None or (  # type: ignore[attr-defined]
            not self._state.adding
            and type(self)
            ._base_manager.filter(pk=self.pk, archive__isnull=False)
            .exists()
        )
        if archived:
            raise ArchivedError(
                f"{_label(type(self))} {self.pk} is archived, so it cannot be {doing}: unarchive it first"
            )

    def save(self, *args: object, **kwargs: object) -> None:
        """Refused while archived."""
        self._refuse("changed")
        super().save(*args, **kwargs)  # type: ignore[arg-type]


def refuse_deleting(sender: type, instance: models.Model, **kwargs: object) -> None:
    """``pre_delete``: a cascade from an active parent must not take an archived row with it."""
    if isinstance(instance, Archivable):
        instance._refuse("deleted")


def refuse_archived(rows: dict[type[models.Model], list[models.Model]]) -> None:
    """Raise :class:`ArchivedError` if any of ``rows``, freshly read, is archived."""
    for model, found in rows.items():
        if not issubclass(model, Archivable):
            continue
        for row in found:
            if row.archive_id is not None:  # type: ignore[attr-defined]
                raise ArchivedError(
                    f"{_label(model)} {row.pk} is archived, so it cannot be trashed: unarchive it first"
                )


def _by_model(
    rows: Iterable[models.Model],
) -> dict[type[models.Model], list[models.Model]]:
    grouped: dict[type[models.Model], list[models.Model]] = {}
    for row in rows:
        if not isinstance(row, Archivable):
            raise TypeError(f"{_label(type(row))} is not Archivable")
        grouped.setdefault(type(row), []).append(row)
    return grouped


def archive(
    root: models.Model, rows: Iterable[models.Model] = (), reason: str = ""
) -> Archive:
    """Archive ``root`` and ``rows``, which the service chose: what "everything of it" means is its call.

    A row already in an archive stays in it; a row in the trash is refused (restore it first).
    """
    with _atomic():
        active: dict[type[models.Model], list[models.Model]] = {}
        for model, found in _by_model([root, *rows]).items():
            # Read again: what the caller holds may be stale.
            fresh = list(
                model._base_manager.filter(
                    pk__in={row.pk for row in found}, archive__isnull=True
                )
            )
            trashed = next(
                (row for row in fresh if getattr(row, "trash_id", None)), None
            )
            if trashed is not None:
                raise ValueError(
                    f"{_label(model)} {trashed.pk} is in the trash: restore it before archiving"
                )
            if fresh:
                active[model] = fresh
        if not any(row.pk == root.pk for row in active.get(type(root), [])):
            raise ValueError(f"{_label(type(root))} {root.pk} is already archived")
        made = Archive.objects.create(
            organization=get_organization(),
            user=get_user(),
            client=get_client(),
            task=get_or_create_task(),
            root_type=ContentType.objects.get_for_model(root),
            root_id=str(root.pk),
            reason=reason,
            contents={_label(model): len(found) for model, found in active.items()},
        )
        for model, found in active.items():
            _mark(model, found, made, ARCHIVE_REASON, field="archive")
        root.archive = made  # type: ignore[attr-defined]
        for model, found in active.items():
            post_archive.send(sender=model, archive=made, rows=found)
    return made


def unarchive(archived: Archive) -> None:
    """Make every row of ``archived`` active again, and stamp who did it. The archive is kept."""
    from django.apps import apps

    if archived.unarchived_at is not None:
        raise ValueError(f"Archive {archived.pk} was unarchived already")
    labels: dict[str, int] = archived.contents  # type: ignore[assignment] -- a JSONField's value
    with _atomic():
        held = {
            model: list(model._base_manager.filter(archive=archived))
            for model in (apps.get_model(label) for label in labels)
        }
        for model, found in held.items():
            _mark(model, found, None, UNARCHIVE_REASON, field="archive")
        Archive.objects.filter(pk=archived.pk).update(
            unarchived_at=timezone.now(),
            unarchived_by=get_user(),
            unarchived_client=get_client(),
        )
        archived.refresh_from_db()
        for model, found in held.items():
            post_unarchive.send(sender=model, archive=archived, rows=found)


__all__ = [
    "ARCHIVE_REASON",
    "UNARCHIVE_REASON",
    "Archivable",
    "ArchivedError",
    "archive",
    "post_archive",
    "post_unarchive",
    "refuse_archived",
    "refuse_deleting",
    "unarchive",
]
