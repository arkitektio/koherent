"""The archive in a schema: the ``Archive`` type, and an unarchive resolver under the service's rules.

Archiving is the service's own mutation: which rows go with a root is its call (``koherent.archive.archive``).
"""

import datetime
from collections.abc import Callable

import strawberry
import strawberry_django
from authentikate.strawberry.types import Client, User
from authentikate.vars import get_organization
from kante.types import Info
from strawberry.scalars import JSON

from koherent import archive as archive_logic
from koherent.models import Archive as ArchiveModel

from .types import Task

#: Raises to refuse ``info``'s caller the archive: a service's permission rule.
Rule = Callable[[Info, ArchiveModel], None]


@strawberry_django.type(
    ArchiveModel,
    pagination=True,
    description="Rows archived together: read-only until unarchived.",
)
class Archive:
    """Rows archived together."""

    id: strawberry.ID
    user: User | None = strawberry_django.field(description="Who archived them.")
    client: Client | None = strawberry_django.field(
        description="The app they were archived with."
    )
    task: Task | None = strawberry_django.field(
        description="The task they were archived under, if any."
    )
    root_id: strawberry.ID = strawberry_django.field(
        description="The id of the row that was archived."
    )
    reason: str = strawberry_django.field(description="Why they were archived.")
    contents: JSON = strawberry_django.field(
        description="How many rows of each model went with it: {'app.Model': 3}."
    )
    created_at: datetime.datetime = strawberry_django.field(
        description="When they were archived."
    )
    unarchived_at: datetime.datetime | None = strawberry_django.field(
        description="When they were unarchived; null while archived."
    )
    unarchived_by: User | None = strawberry_django.field(
        description="Who unarchived them."
    )
    unarchived_client: Client | None = strawberry_django.field(
        description="The app they were unarchived with."
    )

    @strawberry_django.field(
        description="The model of the row that was archived, as `app.Model`.",
        only=["root_type"],
    )
    def root_model(self) -> str:
        """``app.Model`` of the archived row."""
        return self.root_type.model_class()._meta.label  # type: ignore[attr-defined,union-attr]


def archive_of(id: strawberry.ID) -> ArchiveModel:
    """The archiving ``id`` of the request's organization."""
    return ArchiveModel.objects.get(pk=id, organization=get_organization())


def make_unarchive(may: Rule) -> Callable[[Info, strawberry.ID], strawberry.ID]:
    """A resolver unarchiving an archiving, when ``may`` lets the caller."""

    def unarchive(info: Info, id: strawberry.ID) -> strawberry.ID:
        found = archive_of(id)
        may(info, found)
        archive_logic.unarchive(found)
        return id

    return unarchive
