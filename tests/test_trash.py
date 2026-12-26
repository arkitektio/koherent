"""Trash, restore and purge over a box, its items and their notes; archive over a box."""

import datetime
from collections.abc import Iterator

import pytest
from authentikate.models import Client, User
from authentikate.vars import client_var, organization_var, user_var
from django.db.models import ProtectedError
from django.utils import timezone

from koherent.archive import ArchivedError, archive, unarchive
from koherent.checks import trashable_models
from koherent.models import Trash
from koherent.strawberry.types import HistoryKind, kind_of
from koherent.trash import (
    TrashConflict,
    TrashOrphan,
    purge,
    purge_expired,
    restore,
    trash,
)
from testing_module.models import Box, Item, Label, Note
from tests.conftest import make_organization


@pytest.fixture
def context(db: None) -> Iterator[tuple[User, Client]]:
    """A user, client and organization in the auth context."""
    user = User.objects.create(sub="1", iss="static_issuer", username="static_issuer_1")
    client = Client.objects.create(client_id="client-1", iss="static_issuer")
    org = make_organization("static_org")
    resets = [
        (user_var, user_var.set(user)),
        (client_var, client_var.set(client)),
        (organization_var, organization_var.set(org)),
    ]
    yield user, client
    for var, reset in resets:
        var.reset(reset)


def test_a_trashed_tree_is_hidden_and_restored(context: tuple[User, Client]) -> None:
    """Trashing a box hides it and its items, writes attributed history, and a restore undoes it."""
    user, client = context
    box = Box.objects.create(name="a")
    item = Item.objects.create(box=box)
    Note.objects.create(item=item)

    made = trash(box)

    assert not Box.objects.exists()
    assert not Item.objects.exists()
    assert Item.all_objects.get().trash == made
    assert made.user == user
    assert made.contents == {"testing_module.Box": 1, "testing_module.Item": 1}
    entry = Box.all_objects.get().provenance_entries.first()
    assert entry.client == client
    assert kind_of(entry.history_type, entry.history_change_reason) is HistoryKind.TRASH

    restore(made)

    assert Box.objects.get().items.get() == item
    assert not Trash.objects.exists()


def test_a_restore_waits_for_what_it_points_at(context: tuple[User, Client]) -> None:
    """An item trashed on its own comes back only once its box is back."""
    box = Box.objects.create(name="a")
    item = Item.objects.create(box=box)
    alone = trash(item)
    with_box = trash(box)

    assert with_box.contents == {"testing_module.Box": 1}
    assert not box.items.exists()
    with pytest.raises(TrashOrphan):
        restore(alone)
    restore(with_box)
    restore(alone)
    assert box.items.get() == item


def test_a_protecting_row_holds_until_it_is_trashed(
    context: tuple[User, Client],
) -> None:
    """A live label protects its box; a trashed one does not, and is restored after it."""
    box = Box.objects.create(name="a")
    label = Label.objects.create(box=box)

    with pytest.raises(ProtectedError):
        trash(box)
    first = trash(label)
    second = trash(box)

    with pytest.raises(TrashOrphan):
        restore(first)
    restore(second)
    restore(first)
    assert Box.objects.get().labels.get() == label


def test_a_trashed_key_is_free_and_purge_ends_it(context: tuple[User, Client]) -> None:
    """A trashed box frees its name; a restore then conflicts, and a purge deletes the tree."""
    box = Box.objects.create(name="a")
    Note.objects.create(item=Item.objects.create(box=box))
    made = trash(box)
    Box.objects.create(name="a")

    with pytest.raises(TrashConflict):
        restore(made)
    purge(made)

    assert Box.all_objects.count() == 1
    assert not Item.all_objects.exists()
    assert not Note.objects.exists()
    assert not Trash.objects.exists()


def test_expired_trash_is_purged(context: tuple[User, Client]) -> None:
    """Only what was trashed before the window is purged."""
    old = trash(Box.objects.create(name="old"))
    trash(Box.objects.create(name="new"))
    Trash.objects.filter(pk=old.pk).update(
        created_at=timezone.now() - datetime.timedelta(days=40)
    )

    assert purge_expired(datetime.timedelta(days=30)) == 1
    assert list(Box.all_objects.values_list("name", flat=True)) == ["new"]


def test_the_test_models_pass_the_checks() -> None:
    """Box and Item are trashable as koherent requires."""
    assert trashable_models(None) == []


def test_an_archived_box_is_read_only_until_unarchived(
    context: tuple[User, Client],
) -> None:
    """Archiving keeps a box visible but refuses writes and trashing; unarchiving is stamped."""
    user, _ = context
    box = Box.objects.create(name="a")

    made = archive(box, reason="project ended")

    assert Box.objects.get().archive == made
    with pytest.raises(ArchivedError):
        box.save()
    with pytest.raises(ArchivedError):
        trash(box)
    entry = box.provenance_entries.first()
    assert (
        kind_of(entry.history_type, entry.history_change_reason) is HistoryKind.ARCHIVE
    )

    unarchive(made)

    box.refresh_from_db()
    box.save()
    made.refresh_from_db()
    assert made.unarchived_by == user
    entry = box.provenance_entries.order_by("-history_id")[1]
    assert (
        kind_of(entry.history_type, entry.history_change_reason)
        is HistoryKind.UNARCHIVE
    )
