"""Soft delete: a row is trashed (hidden, restorable) before it is purged (deleted).

A model opts in with :class:`Trashable` and a ``ProvenanceField`` (the checks in
:mod:`koherent.checks` refuse one without). :func:`trash` marks the row and everything a delete
of it would cascade to with one :class:`~koherent.models.Trash`; :func:`restore` unmarks them;
:func:`purge` runs the real delete. Every mark is a history row, reasoned
:data:`TRASH_REASON` or :data:`RESTORE_REASON` and attributed like any other change.

Raw SQL does not see the managers: it must say ``trash_id IS NULL`` itself.
"""

import datetime
import logging
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from typing import Any

from authentikate.vars import get_client, get_organization, get_user
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, models, router, transaction
from django.db.models.deletion import Collector, ProtectedError, RestrictedError
from django.dispatch import Signal
from django.utils import timezone
from simple_history.exceptions import NotHistoricalModelError
from simple_history.utils import bulk_update_with_history

from koherent.models import Trash
from koherent.utils import get_or_create_task

logger = logging.getLogger(__name__)

#: The change reason of the history row a trashing writes.
TRASH_REASON = "koherent:trash"
#: The change reason of the history row a restore writes.
RESTORE_REASON = "koherent:restore"

#: Per model, like Django's delete signals, inside the transaction: ``sender`` the model, ``trash``, ``rows``.
#: Sent once its rows are trashed.
post_trash = Signal()
#: Sent once its rows are back.
post_restore = Signal()
#: Sent before a purge deletes anything.
pre_purge = Signal()


class TrashConflict(ValueError):
    """A restore would break a unique constraint: a live row took the key meanwhile."""


class TrashOrphan(ValueError):
    """A restore would bring rows back under a row that is in another trash."""


class TrashQuerySet(models.QuerySet):
    """A queryset that can ask for live or trashed rows explicitly."""

    def live(self) -> "TrashQuerySet":
        """Only the rows not in any trash."""
        return self.filter(trash__isnull=True)

    def trashed(self) -> "TrashQuerySet":
        """Only the rows in a trash."""
        return self.filter(trash__isnull=False)


class HidesTrash:
    """Mixed into a manager: its querysets leave trashed rows out.

    Compose it with a model's own manager (``class FolderManager(HidesTrash, Manager)``). Never
    a base manager: the cascade, forward FKs and purges go through that and must see everything.
    """

    def get_queryset(self) -> models.QuerySet:
        """The rows not in any trash."""
        return super().get_queryset().filter(trash__isnull=True)  # type: ignore[misc]


class TrashManager(HidesTrash, models.Manager.from_queryset(TrashQuerySet)):  # type: ignore[misc]
    """The default manager of a :class:`Trashable`: live rows only."""


class Trashable(models.Model):
    """A model whose rows are trashed before they are purged.

    ``objects`` hides trashed rows, and so do reverse relations; ``all_objects`` sees them. A
    subclass declaring its own manager mixes in :class:`HidesTrash` and keeps it the default.
    """

    trash = models.ForeignKey(
        "koherent.Trash",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="The trashing that holds it; null while it is live",
    )

    objects = TrashManager()
    all_objects = models.Manager.from_queryset(TrashQuerySet)()

    class Meta:
        """Abstract; ``objects`` stays the default manager whatever a subclass adds."""

        abstract = True
        default_manager_name = "objects"


def UniqueLive(*fields: str, name: str) -> models.UniqueConstraint:  # noqa: N802 -- reads as a constraint class
    """A unique constraint over live rows only: a trashed row frees its key."""
    return models.UniqueConstraint(
        fields=list(fields), condition=models.Q(trash__isnull=True), name=name
    )


def _atomic() -> AbstractContextManager[None]:
    """``transaction.atomic()``, typed: Django ships no stubs here."""
    return transaction.atomic()  # type: ignore[return-value]


def history_attrs() -> dict[str, Any]:
    """What koherent's history hook sets, for the bulk paths that skip it."""
    return {"client": get_client(), "task": get_or_create_task()}


def _label(model: type[models.Model]) -> str:
    return model._meta.label  # type: ignore[attr-defined] -- set by Django's metaclass


def _mark(
    model: type[models.Model],
    rows: list[models.Model],
    trash: models.Model | None,
    reason: str,
    field: str = "trash",
) -> None:
    """Point ``rows``' ``field`` at ``trash`` (None: clear it), with a history row each.

    A bulk update: no ``save()``, so an archived row's guard does not stand in the way.
    """
    for row in rows:
        setattr(row, field, trash)
    try:
        bulk_update_with_history(
            rows,
            model,
            [field],
            default_user=get_user(),
            default_change_reason=reason,
            manager=model._base_manager,
            custom_historical_attrs=history_attrs(),
        )
    except NotHistoricalModelError:
        model._base_manager.bulk_update(rows, [field])


def _collect(root: models.Model) -> dict[type[models.Model], list[models.Model]]:
    """The live rows a delete of ``root`` would take, by model; raises as that delete would.

    A multi-table parent row is left to its child, which carries the parent's column.
    """
    collector = Collector(
        using=router.db_for_write(type(root), instance=root), origin=root
    )
    try:
        collector.collect([root])
    except ProtectedError as error:
        # A link from a row already in the trash does not hold: it goes, or comes back, first.
        if any(row.trash_id is None for row in error.protected_objects):
            raise
    except RestrictedError as error:
        if any(row.trash_id is None for row in error.restricted_objects):
            raise
    # Trashable rows land in `data`, never `fast_deletes`: their history's post_delete
    # receivers (required, koherent.E001) keep Django from fast-deleting them.
    pks = {
        model: {row.pk for row in rows}
        for model, rows in collector.data.items()
        if issubclass(model, Trashable)
    }
    found: dict[type[models.Model], list[models.Model]] = {}
    for model, ids in pks.items():
        children = set().union(
            *(
                i
                for other, i in pks.items()
                if other is not model and issubclass(other, model)
            )
        )
        ids = ids - children
        if ids:
            # Fetched again: the collector may have loaded only the columns it needed.
            rows = list(model._base_manager.filter(pk__in=ids, trash__isnull=True))
            if rows:
                found[model] = rows
    from koherent.archive import refuse_archived

    refuse_archived(found)
    return found


def _models_of(trash: Trash) -> list[type[models.Model]]:
    from django.apps import apps

    labels: dict[str, int] = trash.contents  # type: ignore[assignment] -- a JSONField's value
    return [apps.get_model(label) for label in labels]


def _held(trash: Trash) -> dict[type[models.Model], list[models.Model]]:
    return {
        model: list(model._base_manager.filter(trash=trash))
        for model in _models_of(trash)
    }


def trash(root: Trashable) -> Trash:
    """Trash ``root`` and every live row a delete of it would cascade to.

    Refused (``ProtectedError``, ``RestrictedError``) where that delete would be. A row already
    in another trash stays in it.
    """
    if not isinstance(root, Trashable):
        raise TypeError(f"{_label(type(root))} is not Trashable")
    if root.trash_id is not None:  # type: ignore[attr-defined]
        raise ValueError(f"{_label(type(root))} {root.pk} is already in the trash")
    with _atomic():
        rows = _collect(root)
        made = Trash.objects.create(
            organization=get_organization(),
            user=get_user(),
            client=get_client(),
            task=get_or_create_task(),
            root_type=ContentType.objects.get_for_model(root),
            root_id=str(root.pk),
            contents={_label(model): len(found) for model, found in rows.items()},
        )
        for model, found in rows.items():
            _mark(model, found, made, TRASH_REASON)
        root.trash = made
        for model, found in rows.items():
            post_trash.send(sender=model, trash=made, rows=found)
    return made


def _refuse_orphans(
    trash: Trash, rows: dict[type[models.Model], list[models.Model]]
) -> None:
    """Refuse to bring a row back while a row it points at is in another trash."""
    for model, found in rows.items():
        for field in model._meta.concrete_fields:  # type: ignore[attr-defined]
            target = field.related_model
            if (
                not field.many_to_one and not field.one_to_one
            ) or field.remote_field.parent_link:
                continue
            if not (isinstance(target, type) and issubclass(target, Trashable)):
                continue
            ids = {getattr(row, field.attname) for row in found} - {None}
            other = (
                target._base_manager.filter(pk__in=ids, trash__isnull=False)
                .exclude(trash=trash)
                .values_list("pk", "trash_id")
                .first()
            )
            if other is not None:
                raise TrashOrphan(
                    f"Its {_label(model)} rows point at {_label(target)} {other[0]}, "
                    f"which is in trash {other[1]}: restore that first"
                )


def _unmark(rows: dict[type[models.Model], list[models.Model]]) -> None:
    """Make ``rows`` live again; a savepoint of its own, so a conflict leaves the rest intact."""
    with _atomic():
        for model, found in rows.items():
            _mark(model, found, None, RESTORE_REASON)


def restore(trash: Trash) -> None:
    """Bring every row of ``trash`` back and end it."""
    with _atomic():
        rows = _held(trash)
        _refuse_orphans(trash, rows)
        try:
            _unmark(rows)
        except IntegrityError as error:
            raise TrashConflict(
                f"A live row took a key of trash {trash.pk} meanwhile: {error}"
            ) from error
        for model, found in rows.items():
            post_restore.send(sender=model, trash=trash, rows=found)
        trash.delete()


Purger = Callable[[models.Model], None]
_purgers: dict[type[models.Model], Purger] = {}


def register_purger(model: type[models.Model], purger: Purger) -> None:
    """Purge ``model``'s rows (and its subclasses') with ``purger`` instead of ``row.delete()``.

    The service's own delete: what it refuses, what it cleans up beyond the cascade.
    """
    _purgers[model] = purger


def _purger_for(model: type[models.Model]) -> Purger:
    for base in model.__mro__:
        if base in _purgers:
            return _purgers[base]
    return lambda row: row.delete()  # pyright: ignore[reportReturnType]


def purge(trash: Trash) -> None:
    """Delete every row of ``trash`` for good, its trashed row first, and end it."""
    with _atomic():
        for model, found in _held(trash).items():
            pre_purge.send(sender=model, trash=trash, rows=found)
        root_model = ContentType.objects.get_for_id(trash.root_type_id).model_class()  # type: ignore[attr-defined]
        if root_model is not None:
            root = root_model._base_manager.filter(pk=trash.root_id).first()
            if root is not None:
                _purger_for(root_model)(root)
        # What its delete did not cascade to (moved since, or the root was gone).
        for model, found in _held(trash).items():
            for row in found:
                _purger_for(model)(row)
        trash.delete()


def purge_expired(older_than: datetime.timedelta) -> int:
    """Purge every trashing older than ``older_than``, oldest first; how many went.

    One refused purge is logged and skipped, not the end of the run.
    """
    expired: Iterable[Trash] = Trash.objects.filter(
        created_at__lt=timezone.now() - older_than
    ).order_by("created_at")
    purged = 0
    for old in expired:
        try:
            purge(old)
        except Exception:
            logger.exception("Could not purge %s", old)
            continue
        purged += 1
    return purged


__all__ = [
    "RESTORE_REASON",
    "TRASH_REASON",
    "HidesTrash",
    "TrashConflict",
    "TrashManager",
    "TrashOrphan",
    "TrashQuerySet",
    "Trashable",
    "UniqueLive",
    "history_attrs",
    "post_restore",
    "post_trash",
    "pre_purge",
    "purge",
    "purge_expired",
    "register_purger",
    "restore",
    "trash",
]
