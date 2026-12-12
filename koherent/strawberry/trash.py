"""The trash in a schema: the ``Trash`` type, and restore / purge resolvers under the service's rules."""

import datetime
from collections.abc import Callable

import strawberry
import strawberry_django
from authentikate.strawberry.types import Client, User
from authentikate.vars import get_organization
from kante.types import Info
from strawberry.scalars import JSON

from koherent import trash as trash_logic
from koherent.models import Trash as TrashModel

from .types import Task

#: Raises to refuse ``info``'s caller the trashing: a service's permission rule.
Rule = Callable[[Info, TrashModel], None]


@strawberry_django.type(
    TrashModel,
    pagination=True,
    description="Rows trashed together: restorable until purged.",
)
class Trash:
    """Rows trashed together."""

    id: strawberry.ID
    user: User | None = strawberry_django.field(description="Who trashed them.")
    client: Client | None = strawberry_django.field(
        description="The app they were trashed with."
    )
    task: Task | None = strawberry_django.field(
        description="The task they were trashed under, if any."
    )
    root_id: strawberry.ID = strawberry_django.field(
        description="The id of the row that was trashed."
    )
    contents: JSON = strawberry_django.field(
        description="How many rows of each model went with it: {'app.Model': 3}."
    )
    created_at: datetime.datetime = strawberry_django.field(
        description="When they were trashed."
    )

    @strawberry_django.field(
        description="The model of the row that was trashed, as `app.Model`.",
        only=["root_type"],
    )
    def root_model(self) -> str:
        """``app.Model`` of the trashed row."""
        return self.root_type.model_class()._meta.label  # type: ignore[attr-defined,union-attr]


def trash_of(id: strawberry.ID) -> TrashModel:
    """The trashing ``id`` of the request's organization."""
    return TrashModel.objects.get(pk=id, organization=get_organization())


def make_restore(may: Rule) -> Callable[[Info, strawberry.ID], strawberry.ID]:
    """A resolver restoring a trashing, when ``may`` lets the caller."""

    def restore(info: Info, id: strawberry.ID) -> strawberry.ID:
        found = trash_of(id)
        may(info, found)
        trash_logic.restore(found)
        return id

    return restore


def make_purge(may: Rule) -> Callable[[Info, strawberry.ID], strawberry.ID]:
    """A resolver purging a trashing for good, when ``may`` lets the caller."""

    def purge(info: Info, id: strawberry.ID) -> strawberry.ID:
        found = trash_of(id)
        may(info, found)
        trash_logic.purge(found)
        return id

    return purge
