# ruff: noqa
import pickle

import yaml


def restore(blob: bytes) -> object:
    yaml.load(blob, Loader=yaml.Loader)  # expect: CWL111
    return pickle.loads(blob)  # expect: CWL111
