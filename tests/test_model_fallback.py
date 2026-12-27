"""When a provider fails, a declared stand-in answers, under the same rules."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from causeway.errors import BudgetExhausted, LimitReached, NotSent
from causeway.evidence import events
from causeway.gateway.model_gateway import ModelReply, ModelUnavailable
from causeway.registry.models import ModelRefused
from causeway.runtime.budgets import RunBudget
from causeway.sdk.app import Daily
from causeway.stores import SqliteStore
from test_true_numbers import SAY, begin, library, of


class Providers:
    """Two providers behind one client. ``down`` says how each of them fails."""

    def __init__(self, **down: Any) -> None:
        self.down, self.asked = down, list[str]()

    def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> Any:
        self.asked.append(model_id)
        fault = self.down.get(model_id)
        if isinstance(fault, Exception):
            raise fault
        return fault or ModelReply("fine", 10, 5, served_by=model_id)


@pytest.mark.parametrize("fault", [TimeoutError("M-1001 timed out"), NotSent("no route"), "text"])
def test_a_stand_in_answers(fault: Any) -> None:
    platform, client = library(fallbacks=("spare",)), Providers(writer=fault)
    run = begin(platform)
    assert run.complete("writer", client, SAY).served_by == "spare"
    assert client.asked == ["writer", "spare"]
    first, second = of(platform, events.MODEL_CALLED)
    assert "instead_of" not in first and second["instead_of"] == "writer"
    # Both attempts are paid: the failed one in full, unless it is known that nothing left.
    lost = 0 if isinstance(fault, NotSent) else 1000
    assert run.model_use.calls == 2 and run.model_use.tokens == lost + 15


def test_nobody_answers() -> None:
    platform = library(fallbacks=("spare",))
    client = Providers(writer=TimeoutError("a"), spare=OSError("secret text"))
    with pytest.raises(ModelUnavailable, match="OSError") as caught:
        begin(platform).complete("writer", client, SAY)
    assert "secret" not in str(caught.value)
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert len(of(platform, events.MODEL_REFUSED)) == 2  # one for each failure, none on top


def test_without_a_declared_stand_in_the_failure_is_the_answer() -> None:
    client = Providers(writer=TimeoutError())
    with pytest.raises(ModelUnavailable):
        begin(library()).complete("writer", client, SAY)
    assert client.asked == ["writer"]


def test_a_stand_in_needs_budget_too() -> None:
    platform, client = library(fallbacks=("spare",)), Providers(writer=TimeoutError())
    run = begin(platform, budget=RunBudget(max_model_tokens=1500))
    with pytest.raises(BudgetExhausted):
        run.complete("writer", client, SAY)
    assert client.asked == ["writer"]


@pytest.mark.parametrize("most", [1001, None])
def test_the_next_model_fits_the_day(most: int | None) -> None:
    platform = library(fallbacks=("spare",), daily=Daily(model_tokens=2000))
    models = platform.models._catalog._cards
    models["third"] = replace(models["spare"], id="third", serves=frozenset({"third"}))
    models["writer"] = replace(models["writer"], fallbacks=("spare", "third"))
    models["spare"] = replace(models["spare"], max_call_tokens=most)
    client = Providers(writer=TimeoutError())
    run = begin(platform)
    assert run.complete("writer", client, SAY).served_by == "third"
    assert client.asked == ["writer", "third"]
    assert run.model_use.tokens == 1015
    with pytest.raises(LimitReached, match=r"daily\.model_tokens: not enough tokens"):
        run.complete("writer", client, SAY)
    assert client.asked == ["writer", "third"]


def test_the_first_choice_must_fit_too(tmp_path: Path) -> None:
    path = tmp_path / "store"
    daily = Daily(model_tokens=1014)
    client = Providers()
    with library(SqliteStore(path), daily=daily, fallbacks=("spare",)) as first:
        assert begin(first).complete("writer", client, SAY).served_by == "writer"
    with library(SqliteStore(path), daily=daily, fallbacks=("spare",)) as second:
        models = second.models._catalog._cards
        models["spare"] = replace(models["spare"], max_call_tokens=999)
        assert begin(second).complete("writer", client, SAY).served_by == "spare"
    assert client.asked == ["writer", "spare"]


def test_only_the_resting_model_fits_the_day() -> None:
    platform = library(fallbacks=("spare",), daily=Daily(model_tokens=4045))
    models = platform.models._catalog._cards
    models["spare"] = replace(models["spare"], max_call_tokens=1001)
    client = Providers(writer=TimeoutError())
    calls(begin(platform), client, 3)
    client.down.clear()
    assert begin(platform).complete("writer", client, SAY).served_by == "writer"


def test_a_model_that_keeps_failing_is_passed_over_for_a_minute() -> None:
    platform, client = library(fallbacks=("spare",)), Providers(writer=TimeoutError())
    now = [0.0]
    platform.models._timer = lambda: now[0]
    run = begin(platform)
    for _ in range(5):
        run.complete("writer", client, SAY)
    assert client.asked.count("writer") == 3 and client.asked.count("spare") == 5
    now[0] = 61
    client.down.clear()
    assert run.complete("writer", client, SAY).served_by == "writer"
    assert run.complete("writer", client, SAY).served_by == "writer"


def test_when_all_are_down_a_call_pays_for_one_failure() -> None:
    platform = library(fallbacks=("spare",))
    client = Providers(writer=TimeoutError(), spare=TimeoutError())
    run = begin(platform)
    for _ in range(10):
        with pytest.raises(ModelUnavailable):
            run.complete("writer", client, SAY)
    assert len(client.asked) == 3 * 2 + 7


def calls(run: Any, client: Any, times: int) -> None:
    for _ in range(times):
        run.complete("writer", client, SAY)


def test_a_client_that_is_set_up_badly_stops_nobody_else() -> None:
    class WithoutKey(Providers):
        pass

    platform = library(fallbacks=("spare",))
    calls(begin(platform), WithoutKey(writer=KeyError("API_KEY")), 4)
    well = Providers()
    assert begin(platform).complete("writer", well, SAY).served_by == "writer"


def test_a_reply_that_names_no_model_is_our_mistake_and_no_outage() -> None:
    class Forgets:
        asked = 0

        def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> Any:
            self.asked += 1
            return ModelReply("fine", 10, 5)  # type: ignore[call-arg]

    client = Forgets()
    with pytest.raises(ModelUnavailable, match="ConfigurationError"):
        begin(library(fallbacks=("spare",))).complete("writer", client, SAY)
    assert client.asked == 1


def test_a_refusal_after_a_failure_is_not_called_a_failure() -> None:
    platform = library(fallbacks=("spare",))
    client = Providers(
        writer=TimeoutError(), spare=ModelReply("fine", 1, 1, served_by="someone-else"))
    with pytest.raises(ModelRefused) as caught:
        begin(platform).complete("writer", client, SAY)
    assert caught.value.reason_code == "model_changed"

    class Pulls(Providers):
        def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> Any:
            platform.store.set_switch("all", off=True, by="ops", reason="test")
            raise TimeoutError

    with pytest.raises(ModelRefused) as caught:
        begin(platform).complete("writer", Pulls(), SAY)
    assert caught.value.reason_code == "kill_switch"


def test_a_stand_in_that_costs_too_much_leaves_the_turn_to_the_next() -> None:
    platform = library(fallbacks=("spare",))
    models = platform.models._catalog._cards
    third = replace(models["spare"], id="third", serves=frozenset({"third"}))
    models.update(
        third=third, spare=replace(third, id="spare", max_call_tokens=5000),
        writer=replace(models["writer"], fallbacks=("spare", "third")),
    )
    client = Providers(writer=TimeoutError())
    run = begin(platform, budget=RunBudget(max_model_tokens=2500))
    assert run.complete("writer", client, SAY).served_by == "third"
    assert client.asked == ["writer", "third"]
    platform.store.set_switch("model:writer", off=True, by="ops", reason="test")
    run = begin(platform, budget=RunBudget(max_model_tokens=2500))
    assert run.complete("writer", client, SAY).served_by == "third"


def test_a_stand_in_that_costs_too_much_leaves_the_turn_to_the_first() -> None:
    platform = library(fallbacks=("spare",))
    models = platform.models._catalog._cards
    models["spare"] = replace(models["spare"], max_call_tokens=5000)
    client = Providers(writer=TimeoutError())
    calls(begin(platform), client, 3)
    client.down.clear()
    run = begin(platform, budget=RunBudget(max_model_tokens=1500))
    assert run.complete("writer", client, SAY).served_by == "writer"


def test_a_resting_model_is_asked_if_it_is_the_only_one() -> None:
    client = Providers(writer=TimeoutError())
    run = begin(library())
    for _ in range(4):
        with pytest.raises(ModelUnavailable):
            run.complete("writer", client, SAY)
    client.down.clear()
    assert run.complete("writer", client, SAY).served_by == "writer"


def test_another_model_under_the_same_name_is_not_a_failure_to_work_around() -> None:
    platform = library(fallbacks=("spare",))
    client = Providers(writer=ModelReply("fine", 1, 1, served_by="someone-else"))
    with pytest.raises(ModelRefused):
        begin(platform).complete("writer", client, SAY)
    assert client.asked == ["writer"]


def test_a_stand_in_that_is_switched_off_is_not_asked() -> None:
    platform, client = library(fallbacks=("spare",)), Providers(writer=TimeoutError())
    platform.store.set_switch("model:spare", off=True, by="ops", reason="test")
    with pytest.raises(ModelUnavailable, match="TimeoutError"):
        begin(platform).complete("writer", client, SAY)
    assert client.asked == ["writer"]
