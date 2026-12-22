# ruff: noqa
from causeway.gateway.transaction_guard import TransactionGuard


def peek(platform, guard: TransactionGuard, thing: TransactionGuard):
    guard._store  # expect: CWL114
    thing._signer  # expect: CWL114
    platform.store.move_action("a", "completed")  # expect: CWL114
    platform.guard = None  # expect: CWL114
