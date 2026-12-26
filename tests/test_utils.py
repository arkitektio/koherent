"""Unit tests for koherent.utils.get_or_create_task."""

from collections.abc import Iterator
from typing import Any, NoReturn

import pytest
from authentikate.base_models import StaticToken
from authentikate.models import Organization, User
from authentikate.provenance.models import ProvenanceToken
from authentikate.vars import organization_var, token_var, user_var
from pytest_django import DjangoAssertNumQueries

from koherent.models import Task
from koherent.utils import get_or_create_task
from koherent.vars import current_provenance, current_task
from tests.conftest import make_organization, provenance_obj

#: Whether the installed authentikate reads the action claims (7.1 and later).
reads_action_claims = "ach" in ProvenanceToken.model_fields
needs_action_claims = pytest.mark.skipif(
    not reads_action_claims,
    reason="authentikate before 7.1 does not read the action claims",
)

needs_args_claim = pytest.mark.skipif(
    "arg" not in ProvenanceToken.model_fields,
    reason="authentikate before 7.2 does not read the args",
)


@pytest.fixture
def auth_context(db: None) -> Iterator[tuple[User, Organization]]:
    """A request-like auth context for the static "test" identity."""
    user = User.objects.create(sub="1", iss="static_issuer", username="static_issuer_1")
    org = make_organization("static_org")
    token = StaticToken(sub="1")

    resets = [
        (token_var, token_var.set(token)),
        (user_var, user_var.set(user)),
        (organization_var, organization_var.set(org)),
        # Tests run in one thread, so a cached row from a previous test (whose
        # transaction was rolled back) would leak through the context variable.
        (current_task, current_task.set(None)),
    ]
    yield user, org
    for var, reset in resets:
        var.reset(reset)


def test_no_provenance_returns_none(auth_context: tuple[User, Organization]) -> None:
    """Without a current provenance token there is nothing to persist."""
    assert get_or_create_task() is None
    assert Task.objects.count() == 0


def test_assigner_is_request_user(auth_context: tuple[User, Organization]) -> None:
    """When the root causer (rcb) matches the token sub, the request user is the assigner."""
    user, org = auth_context
    reset = current_provenance.set(provenance_obj(tsk="task-x", rcb="1"))
    try:
        task = get_or_create_task()
        assert task is not None
        assert task.assigner == user
        assert task.assigner_sub == "1"
        assert task.organization == org
        # Repeated calls return the cached row without duplicating it.
        assert get_or_create_task() == task
        assert Task.objects.count() == 1
    finally:
        current_provenance.reset(reset)


def test_unresolvable_assigner_keeps_raw_sub(
    auth_context: tuple[User, Organization],
) -> None:
    """An rcb with no local user row falls back to null + raw sub."""
    reset = current_provenance.set(provenance_obj(tsk="task-y", rcb="ghost"))
    try:
        task = get_or_create_task()
        assert task is not None
        assert task.assigner is None
        assert task.assigner_sub == "ghost"
    finally:
        current_provenance.reset(reset)


def test_no_organization_returns_none(auth_context: tuple[User, Organization]) -> None:
    """Without an organization in the auth context nothing is persisted."""
    reset_org = organization_var.set(None)
    reset_provenance = current_provenance.set(provenance_obj(tsk="task-z", rcb="1"))
    try:
        assert get_or_create_task() is None
        assert Task.objects.count() == 0
    finally:
        current_provenance.reset(reset_provenance)
        organization_var.reset(reset_org)


def test_token_fields_are_persisted(auth_context: tuple[User, Organization]) -> None:
    """The task tree, agent and args-hash claims land on the task row."""
    provenance = provenance_obj(
        tsk="task-f",
        parent="parent-1",
        root="root-1",
        rcb="1",
        agent_sub="agent-7",
        agent_cid="agent-client",
        args_hash="abc123",
        action=("12", "sha-seg", "segment"),
    )
    reset = current_provenance.set(provenance)
    try:
        task = get_or_create_task()
        assert task is not None
        if reads_action_claims:
            assert (task.action_id, task.action_hash, task.action_name) == (
                "12",
                "sha-seg",
                "segment",
            )
        assert task.parent_task_id == "parent-1"
        assert task.root_task_id == "root-1"
        assert task.caller_sub == "1"
        assert task.agent_sub == "agent-7"
        assert task.agent_client_id == "agent-client"
        assert task.issuer == "rekuest"
        assert task.args_hash == "abc123"
    finally:
        current_provenance.reset(reset)


@needs_action_claims
def test_an_older_row_learns_its_action_from_a_newer_token(
    auth_context: tuple[User, Organization],
) -> None:
    """A row made before the issuer named actions is filled in once a token does."""
    reset = current_provenance.set(provenance_obj(tsk="task-old"))
    try:
        task = get_or_create_task()
        assert task is not None and task.action_hash is None
    finally:
        current_provenance.reset(reset)
    current_task.set(None)

    reset = current_provenance.set(
        provenance_obj(tsk="task-old", action=("3", "sha-x", "track"))
    )
    try:
        task = get_or_create_task()
        assert task is not None
        task.refresh_from_db()
        assert (task.action_id, task.action_hash, task.action_name) == (
            "3",
            "sha-x",
            "track",
        )
    finally:
        current_provenance.reset(reset)


@needs_args_claim
def test_a_task_keeps_its_args(auth_context: tuple[User, Organization]) -> None:
    """The signed args land on the row, on the first token that carries them."""
    args = {"image": "12", "flow_threshold": 0.4, "mask": None}
    hashed = provenance_obj(args=args).ahs
    # The same task three times: an older issuer, args that are not the hashed ones, the args.
    lying = provenance_obj(tsk="task-args", args=args).model_copy(
        update={"arg": {"image": "13"}}
    )
    rows = set()
    for provenance, expected in [
        (provenance_obj(tsk="task-args", args_hash=hashed), None),
        (lying, None),
        (provenance_obj(tsk="task-args", args=args), args),
    ]:
        current_task.set(None)
        reset = current_provenance.set(provenance)
        try:
            task = get_or_create_task()
            assert task is not None
            task.refresh_from_db()
            assert task.args == expected
            rows.add(task.pk)
        finally:
            current_provenance.reset(reset)
    assert len(rows) == 1


def test_cache_misses_on_new_task_id(auth_context: tuple[User, Organization]) -> None:
    """A token with a different task id bypasses the cached row."""
    reset = current_provenance.set(provenance_obj(tsk="task-a", rcb="1"))
    try:
        first = get_or_create_task()
    finally:
        current_provenance.reset(reset)

    reset = current_provenance.set(provenance_obj(tsk="task-b", rcb="1"))
    try:
        second = get_or_create_task()
        assert second is not None
        assert second != first
        assert Task.objects.count() == 2
    finally:
        current_provenance.reset(reset)


def test_concurrent_create_race_resolves_existing_row(
    auth_context: tuple[User, Organization], monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a concurrent request wins the insert race, the existing row is used."""
    from django.db import IntegrityError

    user, org = auth_context
    real_create = Task.objects.create

    def lost_race(**kwargs: Any) -> NoReturn:
        # The concurrent request inserts the row between our existence check
        # and our insert attempt.
        real_create(
            task_id="task-race",
            root_task_id="task-race",
            assigner=user,
            assigner_sub="1",
            caller_sub="1",
            agent_sub="1",
            agent_client_id="static",
            issuer="rekuest",
            token_id="jti-race",
            organization=org,
        )
        raise IntegrityError("duplicate key value violates unique constraint")

    monkeypatch.setattr(Task.objects, "create", lost_race)
    reset = current_provenance.set(provenance_obj(tsk="task-race", rcb="1"))
    try:
        task = get_or_create_task()
        assert task is not None
        assert task.task_id == "task-race"
        assert Task.objects.count() == 1
    finally:
        current_provenance.reset(reset)


def test_existing_task_row_skips_assigner_lookup(
    auth_context: tuple[User, Organization],
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    """The warm path costs one query and never resolves the assigner."""
    _, org = auth_context
    existing = Task.objects.create(
        task_id="task-warm",
        root_task_id="task-warm",
        assigner_sub="ghost",
        caller_sub="ghost",
        agent_sub="1",
        agent_client_id="static",
        issuer="rekuest",
        token_id="jti-warm",
        organization=org,
    )

    # "ghost" doesn't match the request user, so the cold path would run the
    # assigner resolution query; the warm path must not.
    reset = current_provenance.set(provenance_obj(tsk="task-warm", rcb="ghost"))
    try:
        with django_assert_num_queries(1):
            assert get_or_create_task() == existing
    finally:
        current_provenance.reset(reset)


def test_existing_task_row_survives_missing_organization(
    auth_context: tuple[User, Organization],
) -> None:
    """An existing row is returned even when the auth context lacks an org."""
    user, org = auth_context
    existing = Task.objects.create(
        task_id="task-noorg",
        root_task_id="task-noorg",
        assigner=user,
        assigner_sub="1",
        caller_sub="1",
        agent_sub="1",
        agent_client_id="static",
        issuer="rekuest",
        token_id="jti-noorg",
        organization=org,
    )

    reset_org = organization_var.set(None)
    reset_provenance = current_provenance.set(provenance_obj(tsk="task-noorg", rcb="1"))
    try:
        assert get_or_create_task() == existing
    finally:
        current_provenance.reset(reset_provenance)
        organization_var.reset(reset_org)


def test_task_of_another_organization_is_refused(
    auth_context: tuple[User, Organization],
) -> None:
    """A task that ran in another org is never attached to this org's rows."""
    user, _ = auth_context
    elsewhere = make_organization("other_org")
    Task.objects.create(
        task_id="task-foreign",
        root_task_id="task-foreign",
        assigner=user,
        assigner_sub="1",
        caller_sub="1",
        agent_sub="1",
        agent_client_id="static",
        issuer="rekuest",
        token_id="jti-foreign",
        organization=elsewhere,
    )

    reset = current_provenance.set(provenance_obj(tsk="task-foreign", rcb="1"))
    try:
        assert get_or_create_task() is None
        assert current_task.get() is None
    finally:
        current_provenance.reset(reset)


def test_lost_race_to_another_organization_is_refused(
    auth_context: tuple[User, Organization], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The race fallback applies the same organization check as the warm path."""
    from django.db import IntegrityError

    user, _ = auth_context
    elsewhere = make_organization("other_org")
    real_create = Task.objects.create

    def lost_race(**kwargs: Any) -> NoReturn:
        real_create(
            task_id="task-race-foreign",
            root_task_id="task-race-foreign",
            assigner=user,
            assigner_sub="1",
            caller_sub="1",
            agent_sub="1",
            agent_client_id="static",
            issuer="rekuest",
            token_id="jti-race-foreign",
            organization=elsewhere,
        )
        raise IntegrityError("duplicate key value violates unique constraint")

    monkeypatch.setattr(Task.objects, "create", lost_race)
    reset = current_provenance.set(provenance_obj(tsk="task-race-foreign", rcb="1"))
    try:
        assert get_or_create_task() is None
    finally:
        current_provenance.reset(reset)
