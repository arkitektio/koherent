"""Composable, semantic filter for the provenance of a model.

The intended use is as a drop-in for any model tracked by a
``koherent.fields.ProvenanceField``: inherit :class:`ProvenanceFilterMixin` into
the model's own ``filter_type`` and it gains a flat ``provenance`` filter that
traverses the history rows (and their task) of every instance.

    from koherent.strawberry import ProvenanceFilterMixin

    @strawberry_django.filter_type(MyModel)
    class MyModelFilter(ProvenanceFilterMixin):
        name: strawberry_django.filters.FilterLookup[str] | None

The exposed filter reads semantically and matches exactly, e.g.::

    myModels(filters: { provenance: { taskId: "task-a", kind: CREATE } })

The reverse relation traversed is ``provenance_entries`` (the default
``related_name`` of ``ProvenanceField``); the mixin assumes the default.
"""

import datetime
import sys

import strawberry
import strawberry_django
from django.db.models import ExpressionWrapper, F, JSONField, Q, QuerySet
from django.db.models.fields.json import (
    KeyTransform,
    KeyTransformExact,
    KeyTransformGte,
    KeyTransformLte,
)
from kante.types import Info
from strawberry.scalars import JSON
from strawberry_django.filters import filter_type, process_filters

from ..models import ProvenanceEntryModel
from .types import HistoryKind, marked_kinds


@strawberry.input(
    description="A condition on one arg of a task. Give a value, a range, or both ends of one; everything given must hold."
)
class TaskArgFilter:
    """One arg of a task, by its port key, compared to a value or a range."""

    key: str = strawberry.field(description="The key of the arg's port.")
    equals: JSON | None = strawberry.field(
        default=strawberry.UNSET,
        description="The arg is exactly this value. Null asks for tasks that ran with the arg left empty.",
    )
    min: float | None = strawberry.field(
        default=None, description="The arg is a number and at least this."
    )
    max: float | None = strawberry.field(
        default=None, description="The arg is a number and at most this."
    )


@strawberry.input(
    description="Which task it was: the action that ran and the args it ran with. Args are only known for tasks whose token carried them, so a condition on an arg never matches the others."
)
class TaskCallFilter:
    """A task by what was called: the action and its args."""

    action: str | None = strawberry.field(
        default=None, description="The name of the action that ran."
    )
    action_hash: str | None = strawberry.field(
        default=None,
        description="The hash of the action that ran: the same function on any rekuest, whatever it was called.",
    )
    args: list[TaskArgFilter] | None = strawberry.field(
        default=None, description="Conditions on its args; all must hold."
    )


def _arg_conditions(value: TaskArgFilter, args_path: str) -> list[Q]:
    """The conditions on one arg of the args column at ``args_path``."""
    # A transform and not an ``args__<key>`` path: a port may be called `contains` or `a__b`.
    # Its type is said here, or the lookups would take a text for JSON that is already written.
    column = ExpressionWrapper(F(args_path), output_field=JSONField())
    arg = KeyTransform(value.key, column)
    conditions = []
    if value.equals is None:
        missing = Q((f"{args_path}__has_key", value.key), _negated=True)
        conditions.append(Q((f"{args_path}__isnull", False)))
        conditions.append(missing | Q(KeyTransformExact(arg, None)))
    elif value.equals is not strawberry.UNSET:
        conditions.append(Q(KeyTransformExact(arg, value.equals)))
    if value.min is not None or value.max is not None:
        # Always both ends: databases order JSON across types (on Postgres `true` is above
        # every number), and only a number lies between two numbers.
        most = sys.float_info.max
        low = -most if value.min is None else value.min
        high = most if value.max is None else value.max
        conditions.append(Q(KeyTransformGte(arg, low)))
        conditions.append(Q(KeyTransformLte(arg, high)))
    return conditions


def task_call_q(value: TaskCallFilter, prefix: str) -> Q:
    """What ``value`` asks of the task at ``prefix`` (``"created_through__"``; ``""`` for tasks themselves).

    For any filter that reaches a koherent ``Task`` over a foreign key.
    """
    conditions = []
    if value.action is not None:
        conditions.append(Q((f"{prefix}action_name", value.action)))
    if value.action_hash is not None:
        conditions.append(Q((f"{prefix}action_hash", value.action_hash)))
    for arg in value.args or []:
        conditions.extend(_arg_conditions(arg, f"{prefix}args"))
    return Q(*conditions)


@filter_type(ProvenanceEntryModel, description="Filter a model by its provenance.")
class ProvenanceFilter:
    """Flat, exact-match filter over a model's provenance entries (history rows).

    Bound to the abstract :class:`ProvenanceEntryModel`; every field is a
    ``filter_field`` resolving against each concrete history model at query time.
    The task attributes are lifted up so consumers never traverse a nested task.
    """

    @strawberry_django.filter_field(description="The task id the change ran under.")
    def task_id(self, value: str, prefix: str) -> Q:
        """Exact match against the task's id."""
        return Q(**{f"{prefix}task__task_id": value})

    @strawberry_django.filter_field(
        description="The root task (the workflow) the change ran under."
    )
    def root_task_id(self, value: str, prefix: str) -> Q:
        """Exact match against the root task id of the task's causal tree."""
        return Q(**{f"{prefix}task__root_task_id": value})

    @strawberry_django.filter_field(
        description="What the task was that the change ran under: its action and args."
    )
    def task_call(self, value: TaskCallFilter, prefix: str) -> Q:
        """Match the action and args of the task."""
        return task_call_q(value, f"{prefix}task__")

    @strawberry_django.filter_field(description="The executing agent client id.")
    def agent_client_id(self, value: str, prefix: str) -> Q:
        """Exact match against the task's executing agent client id."""
        return Q(**{f"{prefix}task__agent_client_id": value})

    @strawberry_django.filter_field(description="The provenance issuer id.")
    def issuer(self, value: str, prefix: str) -> Q:
        """Exact match against the task's issuer id."""
        return Q(**{f"{prefix}task__issuer": value})

    @strawberry_django.filter_field(
        description="The sub of the user who made the change."
    )
    def changed_by(self, value: str, prefix: str) -> Q:
        """Exact match against the sub of the user who made the change."""
        return Q(**{f"{prefix}history_user__sub": value})

    @strawberry_django.filter_field(description="The kind of change.")
    def kind(self, value: HistoryKind, prefix: str) -> Q:
        """Match the change kind: simple_history's code, koherent's own marks by their reason."""
        marked = marked_kinds()
        reason = f"{prefix}history_change_reason"
        for why, marked_kind in marked.items():
            if value is marked_kind:
                return Q((f"{prefix}history_type", "~"), (reason, why))
        kind = Q((f"{prefix}history_type", value.value))
        if value is HistoryKind.UPDATE:
            plain = Q((f"{reason}__in", list(marked)), _negated=True) | Q(
                (f"{reason}__isnull", True)
            )
            return Q(kind, plain)
        return kind

    @strawberry_django.filter_field(description="Only changes at or after this date.")
    def changed_since(self, value: datetime.datetime, prefix: str) -> Q:
        """Keep entries whose change date is at or after ``value``."""
        return Q(**{f"{prefix}history_date__gte": value})

    @strawberry_django.filter_field(description="Only changes at or before this date.")
    def changed_before(self, value: datetime.datetime, prefix: str) -> Q:
        """Keep entries whose change date is at or before ``value``."""
        return Q(**{f"{prefix}history_date__lte": value})


@strawberry.input(description="Filter a model by its provenance.")
class ProvenanceFilterMixin:
    """Drop-in mixin adding a flat ``provenance`` filter to a model's filter.

    Inherit it into a ``filter_type`` for any model tracked by a
    ``ProvenanceField`` to expose a ``provenance`` filter.
    """

    @strawberry_django.filter_field
    def provenance(
        self,
        value: ProvenanceFilter,
        prefix: str,
        queryset: QuerySet,
        info: Info,
    ) -> tuple[QuerySet, Q]:
        """Apply the nested provenance filter across the instance's history rows.

        Traversing the one-to-many ``provenance_entries`` relation joins one row
        per matching history entry, so ``distinct()`` keeps an instance from being
        returned once per matching entry.
        """
        queryset, q = process_filters(
            value,  # type: ignore[arg-type]  # ProvenanceFilter is a strawberry type at runtime
            queryset,
            info,
            prefix=f"{prefix}provenance_entries__",
        )
        return queryset.distinct(), q


__all__ = [
    "ProvenanceFilter",
    "ProvenanceFilterMixin",
    "TaskArgFilter",
    "TaskCallFilter",
    "task_call_q",
]
