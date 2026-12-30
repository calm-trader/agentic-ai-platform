"""The same capability stop applies before, during and after a rename."""

import pytest

from causeway.errors import ConfigurationError, ContractViolation, PolicyDenied
from causeway.stores import SqliteStore
from guard_kit import LEND
from store_helpers import asked, begin, draft, proposed, record
from test_old_and_new_release import lend
from test_old_and_new_release import release as release

LONG = "branch." + "x" * 194


def switch(console, name, off=True):
    console.set_switch("capability:" + name, off=off, by="ops", reason="pause loans")


def renamed(store, build, name="branch"):
    build(store, app="1")
    return build(store, ("lend_tool",), app="2", lend_tool=name)


@pytest.mark.parametrize("name", ["branch", LONG])
def test_old_console(store, release, name):
    middle = renamed(store, release, name)
    current = release(store, app="3")
    switch(middle.platform, name)
    assert current.refused(lambda: lend(current, "lend_tool", "41")) == "kill_switch"
    assert not current.library.landed
    store.verify()


def test_late_stop(store, release):
    middle = renamed(store, release)
    current = release(store, app="3")
    current.broker.when_asked = lambda: switch(middle.platform, "branch")
    assert current.refused(lambda: lend(current, "lend_tool", "41")) == "kill_switch"
    assert not current.events("tool.action_started")


def test_released(store, release):
    middle = renamed(store, release)
    current = release(store, app="3")
    switch(middle.platform, "branch")
    switch(store, "branch", False)
    switch(store, "sell_tool")
    assert current.run().act("lend_tool", LEND, key="loan").verified
    store.verify()


def test_restart(tmp_path, release):
    path = tmp_path / "live"
    with SqliteStore(path) as store:
        renamed(store, release)
        release(store, app="3")
        switch(store, "branch")
        switch(store, "lend_tool")
        switch(store, "lend_tool", False)
    with SqliteStore(path) as store:
        current = release(store, app="3")
        assert current.refused(lambda: lend(current, "lend_tool", "41")) == "kill_switch"
        switch(current.platform, "branch", False)
        lend(current, "lend_tool", "42")
        store.verify()


def test_direct(store):
    item = record()
    store.create_action(item, proposed(item))
    switch(store, item.intent.capability)
    with pytest.raises(PolicyDenied, match="switched off"):
        begin(store, item)


def test_alias(store, release):
    middle = renamed(store, release)
    switch(middle.platform, "lend_tool")
    assert middle.refused(lambda: lend(middle, "branch", "41")) == "kill_switch"


@pytest.mark.parametrize("used", ["stop", "action"])
def test_long_name(store, release, used):
    if used == "action":
        # The SDK proposal names the capability in a size-limited open field.
        # A direct client can propose it without that optional field.
        item = record(capability=LONG)
        store.create_action(item, asked(item))
    middle = renamed(store, release, LONG)
    if used == "stop":
        switch(middle.platform, LONG)
    with pytest.raises(ConfigurationError, match="missing capabilities") as caught:
        release(store, app="3")
    assert LONG in str(caught.value)
    release(store, (LONG,), app="3")


def test_advice(store, release):
    middle = renamed(store, release)
    lend(middle, "branch", "41")
    with pytest.raises(ConfigurationError) as caught:
        release(store, app="3")
    text = str(caught.value)
    assert "formerly=('branch',)" in text and "retired" not in text
    release(store, ("branch",), app="3")


def test_large_page(store):
    first = store.append(draft("app.note"))
    store.append(draft("app.note", run_id="other"))
    for size in (2**63 - 1, 2**63, 2**10000):
        try:
            assert store.events(after=size) == ()
            assert store.events(run_id=first.run_id, limit=size) == (first,)
        except OverflowError:
            pytest.fail("SQLite saw an integer beyond the last possible row")
    for arguments in ({"limit": 0}, {"limit": False}, {"after": -1}, {"after": True}):
        with pytest.raises(ContractViolation, match="whole number"):
            store.events(**arguments)
