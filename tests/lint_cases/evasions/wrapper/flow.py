# ruff: noqa
import tools
from transport import deliver as innocent, quiet


def step(url):
    quiet(url)
    innocent(url)  # expect: CWL101
    tools.release(None, None)  # expect: CWL112
