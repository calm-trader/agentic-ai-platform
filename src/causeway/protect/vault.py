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
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any, Final, Protocol

from ..canonical import CanonicalEncodingError, canonical_json
from ..contracts.labels import DataLabel, Fallback, LabelScheme
from ..errors import ContractViolation, ValidationFailed
from .detect import detect, detector_labels, fold

MIN_KNOWN_LENGTH: Final = 4
"""Copies of a protected value shorter than this are not searched for in other text.
Replacing every "42" in a document would destroy it and protect nobody."""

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
class _Span:
    start: int
    end: int
    labels: frozenset[str]
    marker: str | None = None


@dataclass(frozen=True, slots=True)
class Typed:
    """One value an agent wrote, to find it again in what a handler gives back."""

    folded: str = field(repr=False)
    """The text the handler got, folded, with every token resolved."""
    own: tuple[tuple[int, int], ...]
    """Which parts of it the agent typed. The rest came out of a token."""
    in_list: bool = False
    """One of many. Then it is found only where it is the whole text."""


@dataclass(slots=True)
class _Known:
    """How to find one protected value again, however it is spaced."""

    pattern: re.Pattern[str]
    needle: str = field(repr=False)
    numeric: bool
    labels: set[str] = field(default_factory=set)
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
        declared = self._labels.get(label)
        held = self._entries.get(value) if isinstance(value, str) else None
        if held is not None and held.label == label:
            return str(value)
        value, inner = self._expand(value)
        try:
            body = canonical_json(value)
        except CanonicalEncodingError as exc:
            raise ContractViolation("a protected value must be plain data") from exc
        if declared.storable and not written:
            self._remember(value, label)
        if declared.fallback is Fallback.WITHHOLD or not declared.storable:
            return WITHHELD
        return self._issue(value, body, declared, inner | {label}, written=written)

    def protect_all(self, value: Any, labels: Iterable[str], *, written: bool = False) -> str:
        """Protect one value that carries several labels, under the strictest of them."""
        every = frozenset(labels)
        if not every:
            raise ContractViolation("protect_all needs at least one label")
        placeholder = self.protect(value, self._strictest(every), written=written)
        entry = self._entries.get(placeholder)
        if entry is not None:
            self._entries[placeholder] = replace(entry, labels=entry.labels | every)
            for label in every if not written else ():
                self._remember(entry.value, label)
        return placeholder

    def protect_tree(
        self, data: Mapping[str, Any], field_labels: FieldLabels
    ) -> dict[str, Any]:
        """Protect every labelled field, for a reader cleared for nothing.

        A key of ``field_labels`` is a field name, matched at any depth, or a dotted
        path. A labelled field is replaced as a whole. The exception is a sentence this
        vault itself completed in ``resolve_tree``: that goes back to the form it had
        with its tokens, so a judge can still read the rest.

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
    ) -> View:
        """``protect_tree`` for a reader who may see the labels in ``clear``.

        ``written`` says which parts the agent wrote. There only values it was shown are
        recognised, and a shape such as a card number gets a token that matches no
        other. ``to_agent=False`` is for a reader that writes nothing back, such as a
        judge or a reviewer: what they read, the agent cannot repeat.

        ``typed`` comes from ``typed_in``, for data a handler returned after it got the
        agent's arguments. Where unlabelled text repeats one, that part counts as
        ``written``. Otherwise a handler that says "noted: ..." would give a right guess
        back as a token and a wrong one as text.
        """
        for declared in field_labels.values():
            for label in _as_set(declared):
                self._labels.get(label)
        clear = frozenset(label for label in clear if self._labels.get(label).storable)
        # Learn every labelled value first, so a copy is caught wherever it sits.
        self._learn(data, field_labels, ())
        tally = _Tally()
        rendered = self._render(data, field_labels, (), clear, tally, written, to_agent, typed)
        return View(rendered, frozenset(tally.clear), tally.tokenised, tally.withheld)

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
            stands_for = canonical_json([entry.label, canonical_json(entry.value), *origin])
            return f"[{entry.label}={self._signer.tag('token', stands_for)}]"

        def walk(item: Any) -> Any:
            if isinstance(item, str):
                return _TOKEN.sub(name, item)
            if isinstance(item, Mapping):
                return {walk(key): walk(child) for key, child in item.items()}
            if isinstance(item, (list, tuple)):
                return [walk(child) for child in item]
            return item

        return {key: walk(value) for key, value in arguments.items()}

    def typed_in(self, arguments: Mapping[str, Any]) -> tuple[Typed, ...]:
        """What the agent typed itself in ``arguments``, given as it wrote them. For
        ``view``. A token this vault no longer knows is left as it is, and then the text
        around it is found nowhere."""
        found: list[Typed] = []

        def walk(item: Any, in_list: bool) -> None:
            if isinstance(item, Mapping):
                item = list(item.values())
            if isinstance(item, (list, tuple)):
                for child in item:
                    walk(child, True)
                return
            if item is None or isinstance(item, bool):
                return
            folded = ""
            own: list[tuple[int, int]] = []
            for piece, is_token in self._pieces(_text(item).strip()):
                part = fold(_text(self._entries[piece].value) if is_token else piece)[0]
                if part and not is_token:
                    own.append((len(folded), len(folded) + len(part)))
                folded += part
            if own and len(folded) >= MIN_KNOWN_LENGTH:
                found.append(Typed(folded, tuple(own), in_list))

        for value in arguments.values():
            walk(value, False)
        return tuple(found)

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
                return token
            if canonical_json(held.value) == body:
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
                return {walk(key): walk(child) for key, child in item.items()}
            if isinstance(item, (list, tuple)):
                return [walk(child) for child in item]
            return item

        return walk(value), frozenset(found)

    def _remember(self, value: Any, label: str) -> None:
        """Note every scalar in ``value`` so a copy elsewhere is recognised."""
        if isinstance(value, Mapping):
            for child in value.values():
                self._remember(child, label)
            return
        if isinstance(value, (list, tuple, Set)):
            for child in value:
                self._remember(child, label)
            return
        if value is None or isinstance(value, bool):
            return
        key = " ".join(fold(_text(value))[0].split())
        if len(key) < MIN_KNOWN_LENGTH:
            return
        known = self._known.get(key)
        if known is None:
            known = self._known[key] = _recognise(key)
            known.shown = any(known.is_in(*text) for text in self._shown_texts.items())
        if label in known.labels:
            return
        known.labels.add(label)
        if known.shown and self._on_label is not None:
            self._on_label(frozenset({label}))

    def note_shown(self, text: str) -> None:
        """Remember what the agent has just read, and every protected value in it. Call it
        for text in clear that reaches the agent by another way than ``view``."""
        folded = fold(text)[0]
        if len(folded) < MIN_KNOWN_LENGTH or folded in self._shown_texts:
            return
        digits = _digits(folded)
        self._shown_texts[folded] = digits
        for known in self._known.values():
            if not known.shown and known.is_in(folded, digits):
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
        self, data: Any, field_labels: FieldLabels, path: tuple[str | int, ...]
    ) -> None:
        labels = self._labels_at(field_labels, path)
        if labels and not self._is_composed(data):
            for label in labels:
                if self._labels.get(label).storable:
                    self._remember(self._expand(data)[0], label)
        for key, child in _children(data):
            self._learn(child, field_labels, (*path, key))

    def _render(
        self,
        data: Any,
        field_labels: FieldLabels,
        path: tuple[str | int, ...],
        clear: frozenset[str],
        tally: _Tally,
        written: Callable[[Path], bool],
        to_agent: bool,
        typed: Sequence[Typed],
    ) -> Any:
        by_agent = written(path)

        def scrub(text: str, context: str) -> str:
            shown, news = self._scrub(text, context, clear, tally, by_agent=by_agent, typed=typed)
            if to_agent and not by_agent:
                self.note_shown(news)
            return shown

        labels = self._labels_at(field_labels, path)
        if labels:
            if labels - clear:
                if self._is_composed(data):
                    return scrub(self._composed[data.strip()], "")
                return self._counted(self.protect_all(data, labels), tally)
            tally.clear.update(labels)
        if isinstance(data, Mapping):
            rendered: dict[Any, Any] = {}
            for key, child in data.items():
                rendered[scrub(str(key), "")] = self._render(
                    child, field_labels, (*path, str(key)), clear, tally, written, to_agent, typed
                )
            return rendered
        if isinstance(data, (list, tuple, Set)):
            items = sorted(data, key=canonical_json) if isinstance(data, Set) else data
            return [
                self._render(
                    child, field_labels, (*path, index), clear, tally, written, to_agent, typed
                )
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
        clear: frozenset[str],
        tally: _Tally,
        *,
        by_agent: bool,
        typed: Sequence[Typed],
    ) -> tuple[str, str]:
        """Replace protected values found inside free text. Also gives the text without
        what the agent typed itself: reading that again is no news to it, and counting it
        as shown would make the next answer to a right guess differ."""
        out: list[str] = []
        news: list[str] = []
        for piece, is_token in self._pieces(text):
            if is_token:
                out.append(piece)
                news.append(piece)
                continue
            own = _own_parts(piece, typed)

            def keep(start: int, end: int, piece: str = piece, own: Any = own) -> None:
                out.append(piece[start:end])
                news.append(_without(piece, start, end, own))

            cursor = 0
            hidden: list[_Span] = []
            for span in self._find(piece, context, by_agent=by_agent, own=own):
                if span.marker is None and span.labels <= clear:
                    # Dropped before merging, or a readable chart that mentions one
                    # hidden number would be hidden with it.
                    tally.clear.update(span.labels)
                else:
                    hidden.append(span)
            for span in _merge(hidden):
                keep(cursor, span.start)
                if span.labels - clear:
                    found = piece[span.start : span.end]
                    theirs = by_agent or _inside(span.start, span.end, own)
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

    def _was_shown(self, text: str) -> bool:
        known = self._known.get(" ".join(fold(text)[0].split()))
        return known is not None and known.shown

    def _find(
        self, text: str, context: str, *, by_agent: bool, own: Sequence[tuple[int, int]]
    ) -> list[_Span]:
        spans = self._find_known(text, shown_only=by_agent, own=own)
        for hit in detect(text, context=context):
            label = self._label_for(hit.detector)
            if label is None:
                marker = WITHHELD
                spans.append(_Span(hit.start, hit.end, frozenset(), marker))
            else:
                spans.append(_Span(hit.start, hit.end, frozenset({label})))
        return spans

    def _find_known(
        self, text: str, *, shown_only: bool, own: Sequence[tuple[int, int]] = ()
    ) -> list[_Span]:
        """Where ``text`` holds a value of this run. ``shown_only`` for an agent's text,
        and ``own`` for the parts of another text that are an agent's."""
        folded, origin = fold(text)
        digits = _digits(folded)
        spans: list[_Span] = []
        for known in self._known.values():
            if not known.is_in(folded, digits):
                continue
            if shown_only and not known.shown:
                self._silent.update(known.labels)
                continue
            spans += [
                _Span(origin[match.start()], origin[match.end() - 1] + 1, frozenset(known.labels))
                for match in known.pattern.finditer(folded)
                if known.shown
                or not _inside(origin[match.start()], origin[match.end() - 1] + 1, own)
            ]
        return spans

    def _resolve(self, name: str, value: Any, found: set[str]) -> Any:
        if isinstance(value, str):
            entry = self._entries.get(value.strip())
            if entry is not None:
                found.update(entry.labels)
                return entry.value
            return self._resolve_text(name, value, found)
        if isinstance(value, Mapping):
            resolved: dict[Any, Any] = {}
            for key, child in value.items():
                resolved[self._resolve_text(name, str(key), found)] = self._resolve(
                    name, child, found
                )
            return resolved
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
        if _TOKEN.search(folded) or _WITHHELD.search(folded):
            raise ValidationFailed(f"{name!r} holds a token that does not belong to this run")
        for match in _TOKEN_LIKE.finditer(folded):
            # "[SSN: kfb...]" with a letter dropped is a damaged token, not prose.
            if _display(match.group(1)) in self._names:
                raise ValidationFailed(f"{name!r} holds a damaged token")


def _own_parts(text: str, typed: Sequence[Typed]) -> list[tuple[int, int]]:
    """Where ``text`` repeats what an agent typed: a whole argument somewhere in it, or
    one argument cut short.

    Less than that does not count. A record may happen to hold one of the words that the
    agent wrote, and if a whole list of guesses were tried against it, one call would do.
    """
    if not typed:
        return []
    folded, origin = fold(text)
    lead = len(folded) - len(folded.lstrip())
    whole = folded.strip()
    begin = whole.rstrip(" .")
    parts: list[tuple[int, int]] = []

    def add(at: int, value: Typed, upto: int) -> None:
        for start, end in value.own:
            end = min(end, upto)
            if start < end:
                parts.append((origin[at + start], origin[at + end - 1] + 1))

    for value in typed:
        if value.in_list:
            if whole == value.folded:
                add(lead, value, len(whole))
            continue
        at = folded.find(value.folded)
        while at >= 0:
            add(at, value, len(value.folded))
            at = folded.find(value.folded, at + len(value.folded))
        if len(begin) >= MIN_KNOWN_LENGTH and value.folded.startswith(begin):
            add(lead, value, len(begin))
    return parts


def _inside(start: int, end: int, parts: Sequence[tuple[int, int]]) -> bool:
    return any(first <= start and end <= last for first, last in parts)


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
    words = [word for word in re.split(r"[\s_.\-]+", key) if word]
    if not words:
        return _Known(re.compile(re.escape(key)), key, numeric=False)
    body = r"[\s_.\-]+".join(re.escape(word) for word in words)
    # An underscore joins words in file names, so it does not count as part of one.
    pattern = re.compile(rf"(?<![^\W_]){body}(?![^\W_])")
    return _Known(pattern, words[0], numeric=False)


def _children(data: Any) -> Sequence[tuple[str | int, Any]]:
    if isinstance(data, Mapping):
        return [(str(key), child) for key, child in data.items()]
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
            )
        merged.append(span)
    return merged
