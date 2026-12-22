# ruff: noqa
import json
import pickle

import yaml


def restore(blob: bytes) -> object:
    yaml.load(blob, Loader=yaml.SafeLoader)
    pickle.dumps({})
    return json.loads(blob)
