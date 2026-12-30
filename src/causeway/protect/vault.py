"""The token vault: what a model sees instead of a protected value.

A model that is not cleared for a label gets ``[SSN:kfbdpalmcg]`` where the number
was. It can still say "send [SSN:kfbdpalmcg] to the agency", and the guard puts the
real value back after it has accepted the action. The model never held the number,
so it cannot leak, paraphrase or be tricked into repeating it.

Tokens belong to one run. They are derived with the platform's key, so nobody can
work a value out from a token without that key, and a token from another run, or one
a model made up, does not resolve.

The vault lives in the memory of the process that runs the guard. After a restart
its tokens no longer resolve and an action that uses one is refused; the action
record already holds resolved values, so an action that is waiting for approval is
not affected. Anyone who can call ``resolve_tree`` can read the values, so an agent
in its own process must be given tokens and never the vault.

**Guessing.** A run can hold a value its agent has only seen as a token, or as nothing.
If the vault reacted when the agent wrote that value, the agent could try birth dates
until one of them was refused. So what an agent writes is compared only with values
that were *shown* to it in clear. A match on any other value has no effect the agent can
see. It is kept for ``take_silent_matches``, and ends up in evidence for a person to
read. How long a call takes is not covered.

**What comes back.** A handler may repeat what it was given. Then a token is put back by
where the value came from and not by recognising it, so that a short value or a number in
another spelling stays a token too. A plain yes or no is given back as it is.
"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from copy import copy as shallow_copy
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import accumulate
from typing import Any, Final, Protocol
from unicodedata import normalize

from ..canonical import CanonicalEncodingError, canonical_json
from ..contracts.labels import DataLabel, Fallback, LabelScheme
from ..errors import ContractViolation, ValidationFailed
from ..stores.codec import dumps
from .detect import Detector, detect, detector_labels, fold, map_unique

MIN_KNOWN_LENGTH: Final = 4
"""Copies of a protected value shorter than this are not searched for in other text.
Replacing every "42" in a document would destroy it and protect nobody. The limit does
not hold where the vault knows that a value went in: a token sent with an action is put
back in what that action returns, and a value that may never be kept is withheld from
the rest of the same data, whatever its length."""


def _long_enough(text: str) -> bool:
    """Composing accents must not drop a protected value below the search limit."""
    return len(normalize("NFD", text)) >= MIN_KNOWN_LENGTH


_TAG_LENGTH: Final = 10
_TAG_LETTERS = str.maketrans("0123456789abcdef", "abcdefghijklmnop")
"""Tags use letters only, so a token can never look like an account number."""

_TOKEN = re.compile(r"\[([A-Za-z0-9_.\-]+):([a-p]{10,64})\]")
WITHHELD = "[withheld]"
"""Says nothing about what was held back. "[NOTES withheld]" would tell a reader that
there are psychotherapy notes, which is the thing being protected."""

_WITHHELD = re.compile(r"\[\s*(?:[A-Za-z0-9_.\-]+\s+)?withheld\s*\]", re.IGNORECASE)
_TOKEN_LIKE = re.compile(r"\[\s*([A-Za-z0-9_.\-]+)\s*:[^\]\n]{0,80}\]?")


FieldLabels = Mapping[str, str] | Mapping[str, frozenset[str]]
"""Field name or dotted path, to the label or labels its value carries."""


Path = tuple[str | int, ...]
"""Where a piece of data sits: field names and list positions, from the outside in."""


class Tagger(Protocol):
    """The one thing the vault needs from the platform signer."""

    def tag(self, context: str, value: str) -> str:
        """A keyed, deterministic tag for ``value`` within ``context``."""
        ...


@dataclass(frozen=True, slots=True)
class View:
    """Data as one model may see it."""

    data: Any
    clear: frozenset[str] = frozenset()
    """Labels of values left readable. These raise the run's high-water mark."""
    tokenised: int = 0
    withheld: int = 0
    unkept: tuple[_Copy, ...] = field(default=(), repr=False)
    """How to find the values in it that may never be kept. For a second ``view`` of data
    that travels with this one. Drop it after that."""


@dataclass(frozen=True, slots=True)
class _Entry:
    value: Any = field(repr=False)
    label: str
    labels: frozenset[str]
    """The label it was protected under, plus labels of anything nested inside it."""
    written: bool = False
    """The agent's own text. Its token must stay apart from the one of an equal value."""


@dataclass(slots=True)
class _Tally:
    clear: set[str] = field(default_factory=set)
    tokenised: int = 0
    withheld: int = 0


@dataclass(frozen=True, slots=True)
class _Reading:
    """One call of ``view``: who reads, and what is known about the data."""

    clear: frozenset[str]
    tally: _Tally
    written: Callable[[Path], bool]
    to_agent: bool
    typed: Sequence[Typed]
    """What counts in this place. See ``_typed_here``."""
    sent: Sequence[Typed]
    """All that the agent sent."""
    unkept: Sequence[_Copy]
    contained: dict[Path, frozenset[str]] = field(default_factory=dict)
    names: bool = False
    """The text is the name of a field."""
    fields: Set[str | tuple[str, ...]] = frozenset()
    """Declared field names and paths."""

    def declared(self, path: Path, key: str) -> bool:
        if not path:
            return key in self.fields
        names = tuple(p for p in path if isinstance(p, str))
        return (*names, key) in self.fields


@dataclass(frozen=True, slots=True)
class _Span:
    start: int
    end: int
    labels: frozenset[str]
    marker: str | None = None
    token: str | None = None
    """The token to put back. Without one, the found text gets its own."""
    written: bool = False
    """It came from the agent's own words, so its token must stay apart from others."""


@dataclass(frozen=True, slots=True)
class _Copy:
    """How to find one value again in a text, at any length."""

    labels: frozenset[str]
    text: str = field(repr=False)
    """Folded, with single spaces."""
    number: Decimal | None = field(default=None, repr=False)
    """What it is worth, if it is a number. 5200.50 and 5,200.5 are the same."""
    pattern: re.Pattern[str] | None = field(default=None, repr=False)
    token: str | None = None
    written: bool = False
    """The agent's own words, behind a token of their own."""

    def places(self, folded: str) -> Iterable[tuple[int, int, bool]]:
        """Where a folded text holds it, and whether it stands for the same there. The
        digits of -5200.50 are in 520050 too, and they are not to be read in clear, but the
        token of the one must not come back for the other."""
        if self.number is not None:
            yield from _same_number(folded, self.number)
        if self.pattern is not None:
            for match in self.pattern.finditer(folded):
                start, end = match.span()
                found = match.group()
                if self.number is not None and found[0] == "(" and ")" not in found:
                    # "(5200)" may be a debt. The sign is not a part of the number.
                    start, found = start + 1, found[1:]
                yield start, end, self._stands_for(found)
        elif self.number is None and folded.strip() == self.text:
            # Only signs, such as "+". Anywhere else they mean nothing.
            yield 0, len(folded), True

    def _stands_for(self, found: str) -> bool:
        if self.number is None:
            # "AB" is another blood type than "AB-".
            return found.endswith("-") or not self.text.endswith("-")
        worth = _number(found)
        if worth is not None:
            return worth == self.number
        # Such as an account number with a space or a hyphen between its groups.
        return self.number >= 0 and self.number == self.number.to_integral_value()


@dataclass(frozen=True, slots=True)
class Typed:
    """One value an agent sent, to find it again in what a handler gives back."""

    folded: str = field(repr=False)
    """The text the handler got, folded, with every token resolved."""
    own: tuple[tuple[int, int], ...]
    """Which parts of it the agent typed. The rest came out of a token."""
    in_list: bool = False
    """One of many. Then it is found only where it is the whole text."""
    sent: tuple[tuple[int, int, _Copy], ...] = ()
    """The parts that came out of a token, and which."""
    inside: tuple[_Copy, ...] = ()
    """Every single value that came out of a token, for text that repeats only that."""
    beside: frozenset[str] = frozenset()
    """All items of that list. What the agent typed in one of several counts as its own only
    where the whole list comes back. Or one call could try a list of guesses on a record."""

    @property
    def number(self) -> Decimal | None:
        """What it is worth, if it is one number and nothing else."""
        return _number(self.folded) if len(self.own) + len(self.sent) == 1 else None


@dataclass(slots=True)
class _Known:
    """How to find one protected value again, however it is spaced."""

    pattern: re.Pattern[str]
    needle: str = field(repr=False)
    numeric: bool
    labels: set[str] = field(default_factory=set)
    outputs: set[str] = field(default_factory=set)
    shown: bool = False
    """Whether the agent has read it in clear, and so could repeat it."""

    def is_in(self, folded: str, digits: str) -> bool:
        """Whether a text holds it. Takes the text folded, and its digits alone."""
        # A plain substring test first: a run can hold thousands of values.
        return self.needle in (digits if self.numeric else folded) and bool(
            self.pattern.search(folded)
        )


class TokenVault:
    """Holds one run's protected values and hands out placeholders for them."""

    def __init__(
        self,
        signer: Tagger,
        run_id: str,
        labels: LabelScheme,
        *,
        detectors: Mapping[str, str] | None = None,
        on_label: Callable[[frozenset[str]], object] | None = None,
    ) -> None:
        """``detectors`` maps a detector name to a label id; see ``detector_labels``.

        ``on_label`` is told when a text the agent has already read turns out to hold a
        protected value. The guard adds those labels to the run's mark.
        """
        self._on_label = on_label
        self._shown_texts: dict[str, str] = {}
        """What the agent read in clear, folded, to its digits alone."""
        self._silent: set[str] = set()
        self._signer = signer
        self._run_id = run_id
        self._labels = labels
        self._label_for = detector_labels(labels, detectors)
        self._entries: dict[str, _Entry] = {}
        self._known: dict[str, _Known] = {}
        self._by_word: dict[str, list[_Known]] = {}
        self._shown_by_word: dict[str, list[str]] = {}
        self._written: dict[str, None] = {}
        self._composed: dict[str, str] = {}
        """Sentences ``resolve_tree`` completed, to the same sentence with its tokens."""
        self._names: dict[str, str] = {}
        for label in labels.all():
            name = _display(label.id)
            if name in self._names:
                raise ContractViolation(
                    f"labels {self._names[name]!r} and {label.id!r} would share a token name"
                )
            self._names[name] = label.id

    def snapshot(self) -> TokenVault:
        """A simulation can read existing tokens without changing the run or its marks."""
        trial = shallow_copy(self)
        trial._on_label = None
        return deepcopy(trial, {id(self._signer): self._signer, id(self._labels): self._labels})

    def __repr__(self) -> str:
        return f"TokenVault(run_id={self._run_id!r}, entries={len(self._entries)})"

    @property
    def run_id(self) -> str:
        """The run whose tokens these are."""
        return self._run_id

    # -- protecting -----------------------------------------------------------

    def protect(self, value: Any, label: str, *, written: bool = False) -> str:
        """Swap ``value`` for its token, or for a marker if the label is withheld.

        The same value and label always give the same token within a run, so a model
        can tell that two fields hold the same thing. Not for a text the agent
        ``written`` itself: its token must not match the one of a value it guessed.
        """
        return self.protect_all(value, {label}, written=written)

    def protect_all(
        self, value: Any, labels: Iterable[str], *, written: bool = False,
    ) -> str:
        """Protect one value under its strictest label."""
        return self._protect(value, frozenset(labels), written=written, learn=True)

    def _protect(self, value: Any, every: frozenset[str], *, written: bool, learn: bool) -> str:
        if not every:
            raise ContractViolation("protect_all needs at least one label")
        label = self._strictest(every)
        declared = self._labels.get(label)
        held = self._entries.get(value) if isinstance(value, str) else None
        if held is not None and held.label == label:
            self._entries[value] = replace(held, labels=held.labels | every)
            return str(value)
        value, inner = self._expand(value)
        try:
            body = dumps(value)
        except CanonicalEncodingError as exc:
            raise ContractViolation("a protected value must be plain data") from exc
        if learn and declared.storable and not written:
            for item in every:
                self._remember(value, item)
        if declared.fallback is Fallback.WITHHOLD or not declared.storable:
            return WITHHELD
        return self._issue(value, body, declared, inner | every, written=written)

    def protect_tree(
        self, data: Mapping[str, Any], field_labels: FieldLabels
    ) -> dict[str, Any]:
        """Protect every labelled field, for a reader cleared for nothing.

        A key of ``field_labels`` is a field name, matched at any depth, or a dotted
        path. A labelled field is replaced as a whole.

        Unlabelled text is searched for values this run has protected and for the
        shapes in ``detect``, because a name in the ``patient`` field usually turns up
        again in ``notes``.
        """
        result: dict[str, Any] = self.view(dict(data), field_labels).data
        return result

    def view(
        self,
        data: Any,
        field_labels: FieldLabels,
        *,
        clear: frozenset[str] = frozenset(),
        written: Callable[[Path], bool] = lambda _: False,
        to_agent: bool = True,
        typed: Sequence[Typed] = (),
        unkept: Sequence[_Copy] = (),
        fields: Set[str | tuple[str, ...]] = frozenset(),
    ) -> View:
        """``protect_tree`` for a reader who may see the labels in ``clear``.

        ``written`` says which parts the agent wrote. There only values it was shown are
        recognised, and a shape such as a card number gets a token that matches no
        other. ``to_agent=False`` is for a reader that writes nothing back, such as a
        judge or a reviewer: what they read, the agent cannot repeat. Such a reader gets a
        labelled sentence that ``resolve_tree`` completed in the form it had with its
        tokens, and can still read the rest. An agent does not, because it wrote the
        sentence, and a hidden field that opens up would tell it that it guessed right.

        ``typed`` comes from ``typed_in``, for data a handler returned after it got the
        agent's arguments. Where unlabelled text repeats one, a token goes back to its
        place, and what the agent typed counts as ``written``. Otherwise a handler that
        says "noted: ..." would give a right guess back as a token and a wrong one as text.

        ``unkept`` is the one of an earlier view of data that goes to the same reader.

        ``fields`` are names at the top of ``data`` that your code declares. They stay as
        they are. For nested records give paths like ("customer", "status"), omitting list indices.
        Other names may be data, such as a table with a person in each key.
        """
        for declared in field_labels.values():
            for label in _as_set(declared):
                self._labels.get(label)
        clear = frozenset(label for label in clear if self._labels.get(label).storable)
        # Learn every labelled value first, so a copy is caught wherever it sits.
        passing = list(unkept)
        tally = _Tally()
        here = _typed_here(typed, frozenset())
        reading = _Reading(clear, tally, written, to_agent, here, typed, passing, fields=fields)
        self._learn(data, field_labels, (), reading, passing, frozenset())
        rendered = self._render(data, field_labels, (), reading)
        return View(
            rendered,
            frozenset(tally.clear),
            tally.tokenised,
            tally.withheld,
            tuple(passing),
        )

    # -- resolving ------------------------------------------------------------

    def resolve_tree(
        self, arguments: Mapping[str, Any]
    ) -> tuple[dict[str, Any], dict[str, frozenset[str]]]:
        """Put real values back, and say which labels each argument now carries.

        A whole-argument token keeps the value's type; one inside a sentence becomes
        text. A value the agent read in clear is found too, so a model that read a
        number in one place cannot launder it by typing it instead of its token. A value
        it was never shown is not reported here; see ``take_silent_matches``.

        Raises ``ValidationFailed`` for a token this run did not issue and for a
        withheld marker. A guess is never passed through as text, because a system
        downstream would file the literal token as somebody's record.
        """
        self._silent.clear()
        resolved: dict[str, Any] = {}
        labels: dict[str, frozenset[str]] = {}
        for name, value in arguments.items():
            found: set[str] = set()
            resolved[name] = self._resolve(name, value, found)
            if found:
                labels[name] = frozenset(found)
                self._note_composed(value, resolved[name])
        return resolved, labels

    def take_silent_matches(self) -> frozenset[str]:
        """The labels of protected values that the arguments last resolved contained and
        that the agent was never shown. A lucky guess, a hidden channel, or a person who
        typed it in. For evidence only: anything the agent notices confirms the guess."""
        found = frozenset(self._silent)
        self._silent.clear()
        return found

    def identify(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """The arguments with each token replaced by a keyed name for what it stands for.

        For comparing two requests. A token differs from run to run, and a repeat may come
        from another run. A value that was typed stays as typed, so it never equals a
        token, right or wrong. Nor does a token for the agent's own words equal the one of
        a value it guessed. The names are for a digest and must not be shown.
        """

        def name(match: re.Match[str]) -> str:
            entry = self._entries.get(match.group())
            if entry is None:
                return match.group()
            origin = [self._run_id, match.group()] if entry.written else []
            stands_for = canonical_json([entry.label, dumps(entry.value), *origin])
            return f"[{entry.label}={self._signer.tag('token', stands_for)}]"

        def walk(item: Any) -> Any:
            if isinstance(item, str):
                return _TOKEN.sub(name, item)
            if isinstance(item, Mapping):
                return map_unique((walk(str(key)), walk(child)) for key, child in item.items())
            if isinstance(item, (list, tuple)):
                return [walk(child) for child in item]
            return item

        return {key: walk(value) for key, value in arguments.items()}

    def typed_in(
        self, arguments: Mapping[str, Any], resolved: Mapping[str, Any] | None = None
    ) -> tuple[Typed, ...]:
        """What the agent sent in ``arguments``, given as it wrote them: which parts it
        typed and which came out of a token. For ``view``.

        After a restart this vault no longer knows the tokens. ``resolved``, the arguments
        the handler got, then says what they stood for. A list was sorted by its real values,
        so nothing says which one an item became. Then all of them count as sent.
        """
        found: list[Typed] = []

        def walk(item: Any, got: Any, in_list: bool) -> None:
            if isinstance(item, Mapping):
                walk(list(item), list(got) if isinstance(got, Mapping) else None, True)
                item = list(item.values())
                got = list(got.values()) if isinstance(got, Mapping) else None
            if isinstance(item, (list, tuple)):
                begun = len(found)
                values = [value for value in got if value is not None] if _is_list(got) else []
                if len(item) == len(values) == 1:
                    walk(item[0], values[0], True)
                    return
                lost = self._unknown_labels(item) if values else frozenset()
                if lost:
                    every = _Copy(lost, "")
                    text = fold(_text(values))[0]
                    copies = tuple(self._copies(values, every))
                    found.append(Typed(text, (), True, ((0, len(text), every),), copies))
                for child in item:
                    if not (lost and self._unknown_labels(child)):
                        walk(child, None, True)
                beside = frozenset(value.folded for value in found[begun:])
                found[begun:] = [replace(value, beside=beside) for value in found[begun:]]
                return
            if item is None or isinstance(item, bool):
                return
            pieces = self._sent_pieces(_text(item).strip(), got)
            real = "".join(piece for piece, _, _ in pieces)
            folded, origin = fold(real)
            if not folded:
                return
            # One character can come from several pieces, for example when an
            # accent follows a token. Give that position to every token involved.
            bounds = [[0, len(folded)]]
            if len(pieces) > 1:
                owners = [i for i, (piece, _, _) in enumerate(pieces) for _ in piece]
                bounds = [[len(folded), 0] for _ in pieces]
                for i in range(len(folded)):
                    left, right = origin(i, i + 1)
                    first, last = owners[left], owners[right - 1]
                    for n in range(first, last + 1):
                        if first == last or pieces[n][1] is not None:
                            bounds[n][0] = min(bounds[n][0], i)
                            bounds[n][1] = i + 1

            own: list[tuple[int, int]] = []
            sent: list[tuple[int, int, _Copy]] = []
            inside: list[_Copy] = []
            for (piece, copy, value), (start, end) in zip(pieces, bounds, strict=True):
                if start >= end:
                    continue
                if copy is None:
                    own.append((start, end))
                else:
                    inside += self._copies(value, copy)
                    original = real[slice(*origin(start, end))]
                    if original != piece:
                        # The original token would lose the accent on reassembly.
                        copy = replace(copy, token=None)
                        inside += self._copies(original, copy)
                    sent.append((start, end, copy))
            found.append(Typed(folded, tuple(own), in_list, tuple(sent), tuple(inside)))

        for name, value in arguments.items():
            walk(value, (resolved or {}).get(name), False)
        return tuple(found)

    def _unknown_labels(self, item: Any) -> frozenset[str]:
        """The labels of the tokens in it that this vault did not issue."""
        if isinstance(item, Mapping):
            item = list(_contents(item))
        if isinstance(item, (list, tuple)):
            return frozenset().union(*map(self._unknown_labels, item))
        if not isinstance(item, str):
            return frozenset()
        return frozenset(
            self._names[match.group(1)]
            for match in _TOKEN.finditer(item)
            if match.group() not in self._entries and match.group(1) in self._names
        )

    def _sent_pieces(self, text: str, resolved: Any) -> list[tuple[str, _Copy | None, Any]]:
        """An argument in parts: the real text, and for a part that was a token what it
        stood for."""
        parts: list[tuple[str, _Copy | None, Any]] = []
        unknown: list[int] = []
        cursor = 0
        for match in _TOKEN.finditer(text):
            token, entry = match.group(), self._entries.get(match.group())
            label = entry.label if entry is not None else self._names.get(match.group(1))
            if label is None:
                continue
            if cursor < match.start():
                parts.append((text[cursor : match.start()], None, None))
            labels = entry.labels if entry is not None else frozenset({label})
            copy = _Copy(labels, "", token=token, written=entry is not None and entry.written)
            if entry is None:
                unknown.append(len(parts))
            value = entry.value if entry is not None else ""
            parts.append((_text(value), copy, value))
            cursor = match.end()
        if cursor < len(text):
            parts.append((text[cursor:], None, None))
        if unknown and resolved is None:
            return [(text, None, None)]
        if len(parts) == 1 and parts[0][1] is not None:
            whole = resolved if unknown else parts[0][2]
            return [(_text(whole).strip(), parts[0][1], whole)]
        if not unknown:
            return parts
        real = _text(resolved)
        split = _split(real, [None if n in unknown else p[0] for n, p in enumerate(parts)])
        if split is None:
            # It does not say what the agent wrote, so nothing in it counts as typed.
            labels = frozenset().union(*(part[1].labels for part in parts if part[1]))
            return [(real, _Copy(labels, ""), real)]
        for number in unknown:
            parts[number] = (split[number], parts[number][1], split[number])
        return parts

    def _copies(self, value: Any, origin: _Copy) -> list[_Copy]:
        """How to find ``value`` and every single value in it."""
        if isinstance(value, Mapping):
            value = list(_contents(value))
        if isinstance(value, (list, tuple, Set)):
            return [
                copy for child in value for copy in self._copies(child, replace(origin, token=None))
            ]
        if value is None or isinstance(value, bool):
            return []
        text = " ".join(fold(_text(value))[0].split())
        if not text:
            return []
        number = _number(text)
        plain = number is not None and len(_digits(text)) < 6
        pattern: re.Pattern[str] | None
        worded = any(char.isalnum() for char in text) and not plain
        if worded and not _long_enough(text) and text.isalnum():
            # "HIV2" holds it, and "about" does not hold "AB".
            before = r"(?<!\d)" if text[0].isdigit() else r"(?<![^\W\d_])"
            after = r"(?!\d)" if text[-1].isdigit() else r"(?![^\W\d_])"
            pattern = re.compile(before + re.escape(text) + after)
        else:
            pattern = _recognise(text).pattern if worded else None
        return [replace(origin, text=text, number=number, pattern=pattern)]

    # -- internals ------------------------------------------------------------

    def _issue(
        self, value: Any, body: str, label: DataLabel, labels: frozenset[str], *, written: bool
    ) -> str:
        origin = ["written"] if written else []
        keyed = self._signer.tag("token", canonical_json([self._run_id, label.id, body, *origin]))
        # Hash the keyed tag so the token does not depend on how a signer formats it:
        # a constant prefix such as "v1:" would otherwise make tokens collide.
        letters = hashlib.sha256(keyed.encode()).hexdigest().translate(_TAG_LETTERS)
        for length in range(_TAG_LENGTH, len(letters) + 1):
            token = f"[{_display(label.id)}:{letters[:length]}]"
            held = self._entries.get(token)
            if held is None:
                self._entries[token] = _Entry(value, label.id, labels, written)
                if written:
                    self._written[token] = None
                return token
            if held.written == written and dumps(held.value) == body:
                self._entries[token] = replace(held, labels=held.labels | labels)
                return token
        raise ContractViolation("could not issue a unique token")  # pragma: no cover

    def _expand(self, value: Any) -> tuple[Any, frozenset[str]]:
        """Resolve tokens inside a value about to be protected.

        A drafted letter may already contain tokens. Its own token must stand for the
        real letter, or resolving it would send placeholders to the recipient.
        """
        found: set[str] = set()

        def swap(match: re.Match[str]) -> str:
            entry = self._entries.get(match.group())
            if entry is None:
                return match.group()
            found.update(entry.labels)
            return _text(entry.value)

        def walk(item: Any) -> Any:
            if isinstance(item, str):
                return _TOKEN.sub(swap, item)
            if isinstance(item, Mapping):
                return map_unique((walk(str(key)), walk(child)) for key, child in item.items())
            if isinstance(item, list):
                return [walk(child) for child in item]
            if isinstance(item, tuple):
                return tuple(walk(child) for child in item)
            if isinstance(item, Set):
                return frozenset(walk(child) for child in item)
            return item

        return walk(value), frozenset(found)

    def _remember(self, value: Any, label: str, output: str | None = None) -> None:
        """Note every scalar in ``value`` so a copy elsewhere is recognised."""
        if isinstance(value, Mapping):
            for child in _contents(value):
                self._remember(child, label)
            return
        if isinstance(value, (list, tuple, Set)):
            for child in value:
                self._remember(child, label)
            return
        if value is None or isinstance(value, bool):
            return
        key = " ".join(fold(_text(value))[0].split())
        if not _long_enough(key):
            return
        known = self._known.get(key)
        if known is None:
            known = self._known[key] = _recognise(key)
            # Every match contains every word. Pick the least common one for each lookup.
            words = _windows(known.needle) if known.numeric else _WORDS.findall(key) or [""]
            index = min(words, key=lambda word: len(self._by_word.get(word, ())))
            self._by_word.setdefault(index, []).append(known)
            index = min(words, key=lambda word: len(self._shown_by_word.get(word, ())))
            known.shown = any(
                known.is_in(text, self._shown_texts[text])
                for text in self._shown_by_word.get(index, ())
            )
        if output is not None:
            known.outputs.add(output)
        if label in known.labels:
            return
        known.labels.add(label)
        if known.shown and self._on_label is not None:
            self._on_label(frozenset({label}))

    def note_shown(self, text: str) -> None:
        """Remember what the agent has just read, and every protected value in it. Call it
        for text in clear that reaches the agent by another way than ``view``."""
        folded = fold(text)[0]
        if not _long_enough(folded) or folded in self._shown_texts:
            return
        digits = _digits(folded)
        self._shown_texts[folded] = digits
        for word in _indexes(folded, digits):
            self._shown_by_word.setdefault(word, []).append(folded)
        for known in self._matches(folded, digits):
            if not known.shown:
                known.shown = True
                if self._on_label is not None:
                    self._on_label(frozenset(known.labels))

    def _note_composed(self, original: Any, resolved: Any) -> None:
        if (
            isinstance(original, str)
            and isinstance(resolved, str)
            and original.strip() not in self._entries
        ):
            self._composed.setdefault(resolved.strip(), original)

    def _strictest(self, labels: Iterable[str]) -> str:
        def strictness(label_id: str) -> tuple[bool, bool, int, str]:
            label = self._labels.get(label_id)
            return (
                not label.storable,
                label.fallback is Fallback.WITHHOLD,
                label.min_class.rank,
                label.id,
            )

        return max(labels, key=strictness)

    def _labels_at(
        self, field_labels: FieldLabels, path: tuple[str | int, ...]
    ) -> frozenset[str]:
        """The labels for a field, by name and by dotted path together."""
        names = [str(part) for part in path if isinstance(part, str)]
        if not path or not isinstance(path[-1], str):
            candidates = {".".join(str(part) for part in path)}
        else:
            candidates = {names[-1], ".".join(names), ".".join(str(part) for part in path)}
        return frozenset().union(
            *(_as_set(field_labels[name]) for name in candidates if name in field_labels)
        )

    def _learn(
        self,
        data: Any,
        field_labels: FieldLabels,
        path: Path,
        reading: _Reading,
        passing: list[_Copy],
        inherited: frozenset[str],
    ) -> frozenset[str]:
        """Learn only leaves. A parent token must also carry its children's labels."""
        declared = self._labels_at(field_labels, path)
        labels = inherited | declared

        def learn(value: Any, output: str | None = None) -> None:
            if not labels or (not reading.to_agent and self._is_composed(value)):
                return
            value = self._expand(value)[0]
            if any(not self._labels.get(label).storable for label in labels):
                passing.extend(self._copies(value, _Copy(labels, "")))
            elif not reading.written(path):
                for label in labels:
                    self._remember(value, label, output)

        if isinstance(data, Mapping):
            top = path[0] if path and reading.to_agent else None
            output = top if isinstance(top, str) and top in reading.fields else None
            for name in data:
                if not reading.declared(path, name):
                    learn(str(name), output)
        elif not isinstance(data, (list, tuple, Set)):
            learn(data)
        contained = labels
        for key, child in _children(data):
            contained |= self._learn(child, field_labels, (*path, key), reading, passing, labels)
        if declared:
            reading.contained[path] = contained
        return contained

    def _render(
        self,
        data: Any,
        field_labels: FieldLabels,
        path: tuple[str | int, ...],
        reading: _Reading,
    ) -> Any:
        by_agent, clear, tally = reading.written(path), reading.clear, reading.tally

        def scrub(text: str, context: str, how: _Reading = reading) -> str:
            shown, news = self._scrub(text, context, how, by_agent=by_agent)
            if reading.to_agent and not by_agent:
                self.note_shown(news)
            return shown

        labels = self._labels_at(field_labels, path)
        if labels:
            if labels - clear:
                if not reading.to_agent and self._is_composed(data):
                    return scrub(self._composed[data.strip()], "")
                guess = by_agent and not self._is_known(data)
                token = self._protect(
                    data, reading.contained[path], written=guess, learn=False
                )
                return self._counted(token, tally)
            tally.clear.update(labels)
        if isinstance(data, Mapping):
            # A handler repeats what it was given in a value. The name of a field is only
            # by chance the same, and without it the answer would be of no use.
            names = replace(reading, typed=(), names=True)
            return map_unique(
                (
                    str(key) if reading.declared(path, key) else scrub(str(key), "", names),
                    self._render(child, field_labels, (*path, str(key)), reading),
                )
                for key, child in data.items()
            )
        if isinstance(data, (list, tuple, Set)):
            items = sorted(data, key=canonical_json) if isinstance(data, Set) else data
            if any(len(value.beside) > 1 for value in reading.sent):
                held = frozenset(
                    fold(_text(item).strip())[0]
                    for item in items
                    if not isinstance(item, (Mapping, list, tuple, Set))
                )
                reading = replace(reading, typed=_typed_here(reading.sent, held))
            return [
                self._render(child, field_labels, (*path, index), reading)
                for index, child in enumerate(items)
            ]
        if data is None or isinstance(data, bool):
            return data
        context = next((part for part in reversed(path) if isinstance(part, str)), "")
        text = _text(data)
        shown = scrub(text, context)
        if isinstance(data, str):
            return shown
        # A number stays a number unless it turned out to be a protected value.
        return data if shown == text else shown

    def _counted(self, placeholder: str, tally: _Tally) -> str:
        if placeholder in self._entries:
            tally.tokenised += 1
        else:
            tally.withheld += 1
        return placeholder

    def _is_composed(self, value: Any) -> bool:
        """Whether this is a sentence around protected values, not one such value."""
        if not isinstance(value, str) or value.strip() not in self._composed:
            return False
        key = " ".join(fold(value)[0].split())
        return key not in self._known

    def _scrub(
        self,
        text: str,
        context: str,
        reading: _Reading,
        *,
        by_agent: bool,
    ) -> tuple[str, str]:
        """Replace protected values found inside free text. Also gives the text without
        what the agent typed itself: reading that again is no news to it, and counting it
        as shown would make the next answer to a right guess differ."""
        clear, tally = reading.clear, reading.tally
        out: list[str] = []
        news: list[str] = []
        for piece, is_token in self._pieces(text):
            if is_token:
                out.append(piece)
                news.append(piece)
                continue
            own, back = _repeated(piece, reading.typed)
            typed = _Places(own)
            back = [span for span in back if span.labels - clear]

            def keep(start: int, end: int, piece: str = piece, own: Any = own) -> None:
                out.append(piece[start:end])
                news.append(_without(piece, start, end, own))

            cursor = 0
            hidden: list[_Span] = []
            spans = self._find(piece, context, by_agent=by_agent, own=typed)
            if not by_agent:
                spans += self._find_sent(piece, reading, spans)
            # Where a whole argument is repeated, its tokens are in a known place.
            whole = _Places((span.start, span.end) for span in back)
            spans = back + [span for span in spans if not whole.hold(span.start, span.end)]
            for span in spans:
                if span.marker is None and span.labels <= clear:
                    # Dropped before merging, or a readable chart that mentions one
                    # hidden number would be hidden with it.
                    tally.clear.update(span.labels)
                else:
                    hidden.append(span)
            for span in _merge(hidden):
                keep(cursor, span.start)
                if span.token is not None:
                    out.append(span.token)
                    tally.tokenised += 1
                elif span.labels - clear:
                    found = piece[span.start : span.end]
                    theirs = by_agent or span.written or typed.hold(span.start, span.end)
                    token = self.protect_all(
                        found, span.labels, written=theirs and not self._was_shown(found)
                    )
                    out.append(self._counted(token, tally))
                else:
                    tally.withheld += 1
                    out.append(span.marker or "")
                cursor = span.end
            keep(cursor, len(piece))
        return "".join(out), "".join(news)

    def _pieces(self, text: str) -> list[tuple[str, bool]]:
        """Split ``text`` around tokens this run issued, which are already safe."""
        pieces: list[tuple[str, bool]] = []
        cursor = 0
        for match in _TOKEN.finditer(text):
            if match.group() in self._entries:
                pieces.append((text[cursor : match.start()], False))
                pieces.append((match.group(), True))
                cursor = match.end()
        pieces.append((text[cursor:], False))
        return pieces

    def _is_known(self, value: Any) -> bool:
        return " ".join(fold(_text(value))[0].split()) in self._known

    def _was_shown(self, text: str) -> bool:
        known = self._known.get(" ".join(fold(text)[0].split()))
        return known is not None and known.shown

    def _find(
        self, text: str, context: str, *, by_agent: bool, own: _Places
    ) -> list[_Span]:
        spans = self._find_known(text, shown_only=by_agent, own=own)
        for hit in detect(text, context=context):
            if hit.detector is Detector.LINK:
                continue  # Egress checks the host. A link alone has no data label.
            label = self._label_for(hit.detector)
            if label is None:
                marker = WITHHELD
                spans.append(_Span(hit.start, hit.end, frozenset(), marker))
            else:
                spans.append(_Span(hit.start, hit.end, frozenset({label})))
        return spans

    def _find_sent(
        self, text: str, reading: _Reading, known: Sequence[_Span]
    ) -> list[_Span]:
        """Where ``text`` holds a value the agent sent as a token, or one that may never be
        kept. Not in what the agent typed next to it: there a right guess would be told
        apart from a wrong one."""
        sent = [copy for value in reading.typed for copy in value.inside]
        # Its own words behind a token are known by no other means, also in a later answer.
        # They come last, or a guess among them would show where the real value is.
        notes = [
            copy
            for token in self._written if not reading.names
            for entry in [self._entries[token]]
            for copy in self._copies(entry.value, _Copy(entry.labels, "", token=token))
            if _long_enough(copy.text)
        ]
        if not (sent or notes or reading.unkept):
            return []
        folded, origin = fold(text)
        own = _Places(_repeated(text, reading.typed, short=True)[0])
        spans: list[_Span] = []

        def look(copies: Sequence[_Copy], taken: _Places) -> None:
            for copy in copies:
                for start, end, same in copy.places(folded):
                    first, last = origin(start, end)
                    if not own.hold(first, last) and not taken.touch(first, last):
                        spans.append(_put_back(first, last, copy, same=same))

        look([*reading.unkept, *(copy for copy in sent if not copy.written)], _Places())
        taken = _Places((span.start, span.end) for span in [*known, *spans])
        look([copy for copy in sent if copy.written] + notes, taken)
        return spans

    def _matches(self, folded: str, digits: str) -> Iterable[_Known]:
        for word in _indexes(folded, digits):
            for known in self._by_word.get(word, ()):
                if known.is_in(folded, digits):
                    yield known

    def key_outputs(self, value: Any) -> list[str]:
        """Declared outputs whose protected keys the agent saw and repeated."""
        folded = fold(_text(value))[0]
        return sorted({name for known in self._matches(folded, _digits(folded))
                       if known.shown for name in known.outputs})

    def _find_known(
        self, text: str, *, shown_only: bool, own: _Places | None = None
    ) -> list[_Span]:
        """Where ``text`` holds a value of this run. ``shown_only`` for an agent's text,
        and ``own`` for the parts of another text that are an agent's."""
        folded, origin = fold(text)
        digits = _digits(folded)
        spans: list[_Span] = []
        for known in self._matches(folded, digits):
            if shown_only and not known.shown:
                self._silent.update(known.labels)
                continue
            for match in known.pattern.finditer(folded):
                first, last = origin(*match.span())
                if known.shown or own is None or not own.hold(first, last):
                    spans.append(_Span(first, last, frozenset(known.labels)))
        return spans

    def _resolve(self, name: str, value: Any, found: set[str]) -> Any:
        if isinstance(value, str):
            entry = self._entries.get(value.strip())
            if entry is not None:
                found.update(entry.labels)
                return deepcopy(entry.value)
            return self._resolve_text(name, value, found)
        if isinstance(value, Mapping):
            return map_unique(
                (self._resolve_text(name, str(key), found), self._resolve(name, child, found))
                for key, child in value.items()
            )
        if isinstance(value, (list, tuple)):
            return [self._resolve(name, child, found) for child in value]
        if value is not None and not isinstance(value, bool):
            for span in self._find_known(str(value), shown_only=True):
                found.update(span.labels)
        return value

    def _resolve_text(self, name: str, text: str, found: set[str]) -> str:
        out: list[str] = []
        for piece, is_token in self._pieces(text):
            if is_token:
                entry = self._entries[piece]
                found.update(entry.labels)
                out.append(_text(entry.value))
                continue
            self._refuse_impostors(name, piece)
            for span in self._find_known(piece, shown_only=True):
                found.update(span.labels)
            out.append(piece)
        return "".join(out)

    def _refuse_impostors(self, name: str, text: str) -> None:
        folded, _ = fold(text)
        if _TOKEN.search(folded):
            error = ValidationFailed(
                "token: unknown here: read the record again, then make the same call"
            )
            error.reason_code = "token_expired"
            raise error
        if _WITHHELD.search(folded):
            raise ValidationFailed(f"{name!r} holds a token that does not belong to this run")
        for match in _TOKEN_LIKE.finditer(folded):
            # "[SSN: kfb...]" with a letter dropped is a damaged token, not prose.
            if _display(match.group(1)) in self._names:
                raise ValidationFailed(f"{name!r} holds a damaged token")


def _repeated(
    text: str, typed: Sequence[Typed], *, short: bool = False
) -> tuple[list[tuple[int, int]], list[_Span]]:
    """Where ``text`` repeats what an agent sent: a whole argument somewhere in it, or one
    argument cut short. First the parts it typed, then the parts that were a token.

    Less than that does not count. A record may happen to hold one of the words that the
    agent wrote, and if a whole list of guesses were tried against it, one call would do.
    What it typed counts from ``MIN_KNOWN_LENGTH`` on, or at any length with ``short``.
    """
    own: list[tuple[int, int]] = []
    back: list[_Span] = []
    if not typed:
        return own, back
    folded, origin = fold(text)
    lead = len(folded) - len(folded.lstrip())
    whole = folded.strip()
    begin = whole.rstrip(" .")

    def add(at: int, value: Typed, upto: int) -> None:
        long = _long_enough(value.folded)
        if long or (short and _stands_alone(folded, at, at + upto)):
            for start, end in value.own:
                end = min(end, upto)
                if start < end:
                    own.append(origin(at + start, at + end))
        # A short number is looked for by its value, or it would be found in every date.
        if (long or value.number is None) and _stands_alone(
            folded, at, at + upto, letters=not long
        ):
            for start, end, copy in value.sent:
                # The first four digits must not turn into the whole account number.
                cut, end = end > upto, min(end, upto)
                if start < end:
                    first, last = origin(at + start, at + end)
                    back.append(_put_back(first, last, copy, same=not cut))

    for value in typed:
        if value.in_list:
            if whole == value.folded:
                add(lead, value, len(whole))
            continue
        at = folded.find(value.folded)
        while at >= 0:
            add(at, value, len(value.folded))
            at = folded.find(value.folded, at + len(value.folded))
        if _long_enough(begin) and value.folded.startswith(begin):
            add(lead, value, len(begin))
        number = value.number
        for start, end, same in _same_number(folded, number) if number is not None else ():
            first, last = origin(start, end)
            back += [_put_back(first, last, copy, same=same) for *_, copy in value.sent]
            if value.own and (short or _long_enough(value.folded)):
                own.append((first, last))
    # Two arguments may be the same, or one may hold the other. The longest is the place.
    # 5200.5 is the beginning of 5200.50 and also the same number. Then it is the number.
    back.sort(key=lambda span: (span.start, -span.end, span.token is None))
    kept: list[_Span] = []
    for span in back:
        if not kept or span.start >= kept[-1].end:
            kept.append(span)
    return own, kept


def _is_list(value: Any) -> bool:
    return isinstance(value, (list, tuple))


def _typed_here(sent: Sequence[Typed], held: frozenset[str]) -> tuple[Typed, ...]:
    """What the agent sent, as it counts in a list with the items ``held``, or in none."""
    return tuple(
        replace(value, own=()) if len(value.beside) > 1 and not value.beside <= held else value
        for value in sent
    )


def _split(text: str, parts: Sequence[str | None]) -> list[str] | None:
    """``text`` cut at the known parts, from left to right. ``None`` stands for a part that
    is not known. Each has at least one character. Takes time in step with the text."""
    found: list[str] = []
    at = 0
    for number, part in enumerate(parts):
        if part is not None:
            if not text.startswith(part, at):
                return None
            found.append(part)
            at += len(part)
            continue
        if number + 1 == len(parts):
            end = len(text)
        elif (after := parts[number + 1]) is None:
            end = at + 1
        elif number + 2 == len(parts):
            end = len(text) - len(after)
        else:
            end = text.find(after, at + 1)
        if end <= at:
            return None
        found.append(text[at:end])
        at = end
    return found if at == len(text) else None


def _put_back(start: int, end: int, copy: _Copy, *, same: bool) -> _Span:
    """A place where a value that was sent comes back. Its token stands there only for the
    ``same`` value. What is left of it gets a token of its own."""
    return _Span(
        start, end, copy.labels, token=copy.token if same else None, written=copy.written
    )


def _stands_alone(folded: str, start: int, end: int, *, letters: bool = True) -> bool:
    """Whether a part of a text is not the middle of a longer word or number."""

    def goes_on(left: str, right: str) -> bool:
        return (left.isdigit() and right.isdigit()) or (
            letters and left.isalnum() and right.isalnum()
        )

    return not (
        (start > 0 and goes_on(folded[start - 1], folded[start]))
        or (end < len(folded) and goes_on(folded[end - 1], folded[end]))
    )


_NUMBER = re.compile(
    r"(?<!\d)(?<!\d[.,:/\-])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?!\d)(?![.,:/\-]\d)"
)
"""A number on its own. Not a part of a date or a time."""


def _number(text: str) -> Decimal | None:
    """What a text is worth, if it is one number and nothing else."""
    if not any(char.isdigit() for char in text) or "_" in text:
        return None
    if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?", text):
        text = text.replace(",", "")
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _same_number(folded: str, number: Decimal) -> Iterable[tuple[int, int, bool]]:
    """Where a folded text has this number, in any spelling, and whether the sign is the
    same. The minus is part of a negative number. In front of another it stays as text."""
    for match in _NUMBER.finditer(folded):
        if Decimal(match.group().replace(",", "")) == abs(number):
            # Also in "87mg" and "CVV917". That hides a "T87" as well.
            start, end = match.span()
            negative = number < 0 and start > 0 and folded[start - 1] in "-\u2212"
            yield start - negative, end, negative or number >= 0


class _Places:
    """Parts of one text, to ask about quickly. A long record can hold very many."""

    def __init__(self, parts: Iterable[tuple[int, int]] = ()) -> None:
        ordered = sorted(parts)
        self._starts = [start for start, _ in ordered]
        self._ends = list(accumulate((end for _, end in ordered), max))
        """The furthest end of all parts up to here."""

    def hold(self, start: int, end: int) -> bool:
        """Whether one of the parts holds all of this."""
        before = bisect_right(self._starts, start)
        return before > 0 and self._ends[before - 1] >= end

    def touch(self, start: int, end: int) -> bool:
        """Whether one of the parts shares anything with this."""
        before = bisect_left(self._starts, end)
        return before > 0 and self._ends[before - 1] > start


def _without(text: str, start: int, end: int, parts: Sequence[tuple[int, int]]) -> str:
    """``text[start:end]`` with ``parts`` cut out, and a break where each one was."""
    kept: list[str] = []
    for first, last in sorted(parts):
        if last <= start or first >= end:
            continue
        kept.append(text[start : max(start, first)])
        start = max(start, last)
    kept.append(text[start:end] if start < end else "")
    return "\n".join(kept)


_WORDS = re.compile(r"[^\W_]+")


def _windows(digits: str) -> list[str]:
    return [digits[i:i + 6] for i in range(len(digits) - 5)]


def _indexes(folded: str, digits: str) -> set[str]:
    """Candidates only. The pattern still checks the whole value and its boundaries."""
    words = set(_WORDS.findall(folded))
    words.add("")  # Punctuation alone.
    words.update(_windows(digits))
    return words


def _digits(folded: str) -> str:
    return "".join(char for char in folded if char.isdigit())


def _as_set(labels: str | frozenset[str]) -> frozenset[str]:
    return frozenset({labels}) if isinstance(labels, str) else labels


def _display(label_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.\-]", "_", label_id).upper()


def _text(value: Any) -> str:
    """How a value reads inside a sentence."""
    if isinstance(value, str):
        return value
    if isinstance(value, date):
        return value.isoformat()
    if value is None or isinstance(value, (bool, int, float, Decimal)):
        return str(value)
    if isinstance(value, (Mapping, list, tuple, Set)):
        return canonical_json(value)
    raise ContractViolation(f"cannot show a {type(value).__name__}; use plain data")


def _recognise(key: str) -> _Known:
    """Match a folded value as a whole word, whatever separates its parts."""
    digits = re.sub(r"[ .\-/()]", "", key)
    if digits.isdigit() and len(digits) >= 6:
        body = r"[\s./_()\-]{0,3}".join(digits)
        return _Known(re.compile(rf"(?<!\d)\(?{body}(?!\d)"), digits, numeric=True)
    # "AB-" is not "AB". Such a sign goes with the value where it is there.
    ending = re.escape(key[len(key.rstrip("_.-")) :])
    words = [word for word in re.split(r"[\s_.\-]+", key) if word]
    if not words:
        return _Known(re.compile(re.escape(key)), key, numeric=False)
    body = r"[\s_.\-]+".join(re.escape(word) for word in words)
    # An underscore joins words in file names, so it does not count as part of one.
    pattern = re.compile(rf"(?<![^\W_]){body}(?:{ending})?(?![^\W_])")
    return _Known(pattern, words[0], numeric=False)


def _contents(data: Mapping[Any, Any]) -> Iterable[Any]:
    yield from data
    yield from data.values()


def _children(data: Any) -> Sequence[tuple[str | int, Any]]:
    if isinstance(data, Mapping):
        return [(str(key), child) for key, child in data.items()]
    if isinstance(data, Set):
        data = sorted(data, key=canonical_json)
    if isinstance(data, (list, tuple)):
        return list(enumerate(data))
    return []


def _merge(spans: list[_Span]) -> list[_Span]:
    """Join overlapping finds, so half of a value is never left behind."""
    merged: list[_Span] = []
    for span in sorted(spans, key=lambda item: (item.start, item.end)):
        if merged and span.start < merged[-1].end:
            last = merged.pop()
            span = _Span(
                last.start,
                max(last.end, span.end),
                last.labels | span.labels,
                last.marker or span.marker,
                # A token stands for all that is replaced, or for none of it.
                next(
                    (
                        each.token
                        for each in (last, span)
                        if each.token
                        and each.start == last.start
                        and each.end >= max(last.end, span.end)
                    ),
                    None,
                ),
                last.written or span.written,
            )
        merged.append(span)
    return merged
