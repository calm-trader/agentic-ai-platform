"""Label checks on what an action carries, before anyone is asked for an opinion.

Three questions, all answered by comparing sets: may this argument hold this kind of
data, does this text contain a shape nobody declared, and may this run send anything
to this destination given what it has already read. They run before the judgment
model, so a model can never talk its way past them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..contracts.labels import LabelScheme
from ..contracts.policy import PublicCode
from ..errors import PolicyDenied
from ..registry.capability import ArgumentSpec, ArgumentType, Capability
from .detect import detect, detector_labels


class ProtectionRefused(PolicyDenied):
    """Protected data was about to go somewhere it may not.

    ``str()`` says only that the action is not permitted. ``reason_code`` and
    ``detail`` name the argument and the label, never a value, and belong in
    restricted evidence: a label id can itself be a disclosure.
    """

    reason_code = "protection_refused"

    def __init__(self, detail: str, *, reason_code: str) -> None:
        super().__init__(PublicCode.NOT_PERMITTED.value, reason_code=reason_code)
        self.detail = detail


def is_prose(spec: ArgumentSpec) -> bool:
    """Whether an argument can carry sentences.

    A string with no pattern can, whether or not its author remembered to say
    ``free_text``, so forgetting the flag does not switch the detectors off.
    """
    text = spec.type in (ArgumentType.STRING, ArgumentType.STRING_LIST)
    return spec.free_text or (text and spec.pattern is None)


def check_arguments(
    capability: Capability,
    arguments: Mapping[str, Any],
    argument_labels: Mapping[str, frozenset[str]],
    labels: LabelScheme,
    *,
    detectors: Mapping[str, str] | None = None,
) -> None:
    """Refuse an argument that carries a label its specification does not accept.

    ``argument_labels`` comes from ``TokenVault.resolve_tree``. The detectors then
    run over prose arguments. What they find belongs to the label with the same id
    as the detector, or the one ``detectors`` names, and is refused unless the
    argument accepts that label.
    """
    specs = {spec.name: spec for spec in capability.arguments}
    for name, found in argument_labels.items():
        spec = specs.get(name)
        if spec is None:
            raise ProtectionRefused(
                f"{name!r} is not an argument of {capability.id!r}",
                reason_code="unknown_labelled_argument",
            )
        for label_id in sorted(found):
            _accept(spec, label_id, labels)

    label_for = detector_labels(labels, detectors)
    for name, spec in specs.items():
        if name not in arguments or not is_prose(spec):
            continue
        value = arguments[name]
        for text in value if isinstance(value, (list, tuple)) else (value,):
            for hit in detect(str(text), context=name):
                label = label_for(hit.detector)
                if label is None:
                    raise ProtectionRefused(
                        f"{name!r} contains a {hit.detector.value}, which has no label here",
                        reason_code="undeclared_identifier",
                    )
                _accept(spec, label, labels)


def _accept(spec: ArgumentSpec, label_id: str, labels: LabelScheme) -> None:
    if not labels.get(label_id).storable:
        # Accepting it in the specification does not help: the action record would
        # keep the value, and this data may not be kept.
        raise ProtectionRefused(
            f"{spec.name!r} carries {label_id!r}, which may never be stored",
            reason_code="label_not_storable",
        )
    if label_id not in spec.accepts_labels:
        raise ProtectionRefused(
            f"{spec.name!r} does not accept {label_id!r}", reason_code="label_not_accepted"
        )


def imply_labels(
    capability: Capability,
    arguments: Mapping[str, Any],
    argument_labels: Mapping[str, frozenset[str]],
) -> dict[str, frozenset[str]]:
    """Add the labels an identifier argument must have, found or not.

    The vault only knows values that passed through it. If a person typed a record
    number into the prompt, the model writes it out raw and no token marks it. An
    argument with a fixed form that accepts only labelled data holds labelled data,
    so it is treated as such. Prose is left alone: accepting a label there means it
    may contain one, not that it does.
    """
    implied = dict(argument_labels)
    for spec in capability.arguments:
        if spec.name in arguments and spec.accepts_labels and not is_prose(spec):
            implied[spec.name] = implied.get(spec.name, frozenset()) | spec.accepts_labels
    return implied


def accepted_labels(capability: Capability) -> frozenset[str]:
    """Every label the capability was registered to handle."""
    return capability.labels.union(*(spec.accepts_labels for spec in capability.arguments))


def check_egress(
    capability: Capability,
    destination: str | None,
    argument_labels: Mapping[str, frozenset[str]],
    run_labels: frozenset[str],
) -> None:
    """Refuse to send data somewhere the capability was not registered to send it.

    ``run_labels`` is the run's high-water mark: every label a model has seen in
    clear. A model can restate what it read in words no pattern recognises, so once
    it has read a label, everything it writes is treated as carrying that label.
    Values that stayed tokens add nothing to the mark.
    """
    if destination is None:
        if capability.destinations is not None:
            raise ProtectionRefused(
                f"{capability.id!r} needs a destination", reason_code="destination_missing"
            )
        return
    # A capability without destinations sends nowhere, whatever a run was given.
    if capability.destinations is None or destination not in capability.destinations:
        raise ProtectionRefused(
            f"{capability.id!r} may not send to this destination",
            reason_code="destination_not_allowed",
        )
    accepted = accepted_labels(capability)
    carried = frozenset().union(*argument_labels.values())
    if carried - accepted:
        raise ProtectionRefused(
            f"{capability.id!r} may not send {sorted(carried - accepted)}",
            reason_code="egress_label_refused",
        )
    if run_labels - accepted:
        raise ProtectionRefused(
            f"the run has read {sorted(run_labels - accepted)}, which {capability.id!r} "
            "may not send",
            reason_code="egress_run_label_refused",
        )
