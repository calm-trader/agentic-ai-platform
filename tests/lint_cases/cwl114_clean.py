# ruff: noqa
class Desk:
    def __init__(self, guard, store) -> None:
        self._guard = guard
        self._store = store

    def ask(self, delegation):
        self._store.action("a-1")
        return self._guard.submit(capability_id="x", arguments={}, delegation=delegation)
