"""System checks: a Trashable or Archivable model's history records its marks; a Trashable hides its trash."""

from typing import Any

from django.apps import apps
from django.core.checks import CheckMessage, Error, Warning, register  # noqa: A004 -- Django's check level
from django.db import models
from simple_history.exceptions import NotHistoricalModelError
from simple_history.utils import get_history_model_for_model


@register()
def trashable_models(app_configs: Any, **kwargs: Any) -> list[CheckMessage]:  # noqa: ANN401 -- Django's check signature
    """Each Trashable model: has a ProvenanceField keeping ``trash``, a hiding default manager, a plain base one."""
    from koherent.trash import HidesTrash, Trashable

    errors: list[CheckMessage] = []
    for model in apps.get_models():
        if not issubclass(model, Trashable):
            continue
        label = model._meta.label  # type: ignore[attr-defined] -- set by Django's metaclass
        try:
            history = get_history_model_for_model(model)
        except NotHistoricalModelError:
            errors.append(
                Error(
                    f"{label} is Trashable without a ProvenanceField: its trashing would leave no history",
                    id="koherent.E001",
                )
            )
        else:
            if "trash" not in {field.name for field in history._meta.fields}:
                errors.append(
                    Error(
                        f"{label} keeps `trash` out of its history: a trashing would not show in it",
                        id="koherent.E002",
                    )
                )
        if not isinstance(model._default_manager, HidesTrash):
            errors.append(
                Error(
                    f"{label}'s default manager does not hide its trash: mix HidesTrash into it",
                    id="koherent.E003",
                )
            )
        if _keeps_keys(model):
            errors.append(
                Warning(
                    f"{label} is unique over trashed rows too: a trashed row keeps its key. Use UniqueLive",
                    id="koherent.W001",
                )
            )
        if isinstance(model._base_manager, HidesTrash):
            errors.append(
                Error(
                    f"{label}'s base manager hides its trash: purges and the cascade must see it",
                    id="koherent.E004",
                )
            )
    return errors


def _keeps_keys(model: type[models.Model]) -> bool:
    """Whether a unique field or constraint of ``model`` also counts trashed rows."""
    opts = model._meta  # type: ignore[attr-defined] -- set by Django's metaclass
    fields = any(
        field.unique
        and not field.primary_key
        and not getattr(field.remote_field, "parent_link", False)
        for field in opts.local_concrete_fields
    )
    constraints = any(
        isinstance(constraint, models.UniqueConstraint) and constraint.condition is None
        for constraint in opts.constraints
    )
    return fields or constraints or bool(opts.unique_together)


@register()
def archivable_models(app_configs: Any, **kwargs: Any) -> list[CheckMessage]:  # noqa: ANN401 -- Django's check signature
    """Each Archivable model has a ProvenanceField keeping ``archive``."""
    from koherent.archive import Archivable

    errors: list[CheckMessage] = []
    for model in apps.get_models():
        if not issubclass(model, Archivable):
            continue
        label = model._meta.label  # type: ignore[attr-defined] -- set by Django's metaclass
        try:
            history = get_history_model_for_model(model)
        except NotHistoricalModelError:
            errors.append(
                Error(
                    f"{label} is Archivable without a ProvenanceField: its archiving would leave no history",
                    id="koherent.E005",
                )
            )
            continue
        if "archive" not in {field.name for field in history._meta.fields}:
            errors.append(
                Error(
                    f"{label} keeps `archive` out of its history: an archiving would not show in it",
                    id="koherent.E006",
                )
            )
    return errors
