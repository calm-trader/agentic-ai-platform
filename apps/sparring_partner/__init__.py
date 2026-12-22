"""The genAI sparring partner: an agent that argues with an ML team.

Before a model change goes to review, it takes the proposal apart. It looks up the
team's own standards, tries to refute every claim the change rests on, asks a board of
model supervisors, and then, if it may, opens a review case and tells the owner.

It was the first application on the platform. Its five capabilities cover every kind of
control: an action that runs by itself until the board worries, one that always waits for
a person, one that needs two people and a fact, and one that never runs.
"""

from .app import build

__all__ = ["build"]
