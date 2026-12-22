# ruff: noqa
def score(rule: str, row: dict) -> object:
    exec("x = 1")  # expect: CWL110
    return eval(rule, {}, row)  # expect: CWL110
