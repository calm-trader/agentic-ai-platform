"""What a capability may give back.

A handler that returns the whole record is the normal case, not a rare mistake, so
the output is rebuilt from the declared fields instead of filtered for bad ones.
"""

from __future__ import annotations

from collections.abc import Mapping, Set
from typing import Any

from ..registry.capability import Capability


def output_labels(capability: Capability) -> dict[str, str]:
    """Field name to label, in the shape ``TokenVault.protect_tree`` takes."""
    return {spec.name: spec.label for spec in capability.outputs if spec.label is not None}


def project_output(
    capability: Capability,
    result_output: Mapping[str, Any],
    permitted: frozenset[str] | None,
    requested: frozenset[str] | None,
) -> tuple[dict[str, Any], frozenset[str]]:
    """Keep declared fields that were both permitted and requested.

    ``None`` means no rule, or no request, narrowed the fields. An empty set means
    none of them. Returns the fields and the labels they carry. Values are still in
    clear: pass them through the vault with ``output_labels`` before anyone sees them.

    An unlabelled field that holds a nested record is dropped too. Its inner fields
    were never declared, and nothing says what they contain.
    """
    kept: dict[str, Any] = {}
    present: set[str] = set()
    protected = output_labels(capability)
    for spec in capability.outputs:
        if spec.name not in result_output:
            continue
        if permitted is not None and spec.name not in permitted:
            continue
        if requested is not None and spec.name not in requested:
            continue
        value = result_output[spec.name]
        label = protected.get(spec.name)
        if label is None and not _is_flat(value):
            continue
        kept[spec.name] = value
        if label is not None:
            present.add(label)
    return kept, frozenset(present)


def _is_flat(value: Any) -> bool:
    if isinstance(value, Mapping):
        return False
    if isinstance(value, (list, tuple, Set)):
        return not any(isinstance(item, (Mapping, list, tuple, Set)) for item in value)
    return True
