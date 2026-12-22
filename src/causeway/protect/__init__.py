"""The data protection plane: labels, tokens and what may leave.

Nothing here asks a model anything. A value is protected because a system of record
labelled it; the pattern detectors are a backstop behind that.
"""

from .detect import Detection, Detector, detect, detector_labels
from .egress import (
    ProtectionRefused,
    accepted_labels,
    check_arguments,
    check_egress,
    imply_labels,
    is_prose,
)
from .outputs import output_labels, project_output
from .vault import MIN_KNOWN_LENGTH, Tagger, TokenVault, View

__all__ = [
    "MIN_KNOWN_LENGTH",
    "Detection",
    "Detector",
    "ProtectionRefused",
    "Tagger",
    "TokenVault",
    "View",
    "accepted_labels",
    "check_arguments",
    "check_egress",
    "detect",
    "detector_labels",
    "imply_labels",
    "is_prose",
    "output_labels",
    "project_output",
]
