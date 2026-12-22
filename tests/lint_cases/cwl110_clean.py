# ruff: noqa
import ast


class Model:
    def eval(self) -> None: ...


def score(rule: str) -> object:
    Model().eval()
    return ast.literal_eval(rule)
