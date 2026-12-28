"""A small drawing kit for the charts, so that they all speak one visual language.

One function per kind of thing. A person is always an amber pill, a model a violet
hexagon, a guard step a blue box with a thick left edge, a system of record a green
box with a header, a store a grey cylinder, a refusal a red octagon. Nothing in the
charts may use a shape or a colour any other way.

Charts are 720 units wide. GitHub shows them at that size on a desktop, so text of 15
units is 15 pixels there. Each chart carries its own light card, which is why it reads
the same in light and dark mode. Standard library only.
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape
from math import atan2, cos, pi, sin

WIDTH = 720
SMALL, BODY, HEAD, TITLE = 15, 16, 18, 23

INK, MUTED, CARD, EDGE = "#1f2328", "#4b535d", "#fbfaf7", "#cfccc3"
KINDS = {  # fill, outline
    "person": ("#fde8c4", "#a8690f"),
    "model": ("#e8dffb", "#6d43c4"),
    "guard": ("#d9e9fb", "#1d5fa8"),
    "record": ("#d6efdf", "#2a7a50"),
    "store": ("#e4e7eb", "#58616b"),
    "refuse": ("#fbdcd8", "#b3261e"),
    "paper": ("#ffffff", "#3d444d"),
}
SANS = "-apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

_WIDTHS = {
    **dict.fromkeys("ijl'", 222),
    **dict.fromkeys(" !,./:;I[]\\ft|", 290),
    **dict.fromkeys("()-r`\"*", 345),
    **dict.fromkeys("cksvxyzJ^", 505),
    **dict.fromkeys("ABEKPSVXY&", 667),
    **dict.fromkeys("CDHNRUw", 722),
    **dict.fromkeys("GOQ", 778),
    **dict.fromkeys("mM", 840),
    **dict.fromkeys("W%@", 960),
}


def measure(text: str, size: float, *, bold: bool = False, mono: bool = False) -> float:
    """A slightly generous width for ``text``, close to the common system fonts."""
    if mono:
        return len(text) * size * 0.615
    units = sum(_WIDTHS.get(char, 560) for char in text)
    return units / 1000 * size * (1.1 if bold else 1.04)


def wrap(text: str, width: float, size: float, *, bold: bool = False) -> list[str]:
    """Break ``text`` into lines no wider than ``width``. A newline always breaks."""
    lines: list[str] = []
    for part in text.split("\n"):
        line = ""
        for word in part.split(" "):
            longer = f"{line} {word}" if line else word
            if line and measure(longer, size, bold=bold) > width:
                lines.append(line)
                line = word
            else:
                line = longer
        lines.append(line)
    return lines


def balance(text: str, width: float, size: float, *, bold: bool = False) -> list[str]:
    """``wrap`` in the same number of lines, but without one lonely word at the end."""
    best = wrap(text, width, size, bold=bold)
    if len(best) > 1:
        narrower = width - 6
        while narrower > width / 2:
            lines = wrap(text, narrower, size, bold=bold)
            if len(lines) > len(best) or any(measure(x, size, bold=bold) > width for x in lines):
                break
            best, narrower = lines, narrower - 6
    return best


class Chart:
    """One picture. Coordinates are the top left corner of a thing, then its size."""

    def __init__(self, question: str, description: str, *, height: int = 0) -> None:
        self.question, self.height, self.description = question, height, description
        self._back: list[str] = []
        self._lines: list[str] = []
        self._front: list[str] = []
        y = 40
        for line in wrap(question, WIDTH - 56, TITLE, bold=True):
            self.text(28, y, line, size=TITLE, bold=True)
            y += 29

    # -- text -----------------------------------------------------------------

    def text(
        self,
        x: float,
        y: float,
        text: str,
        *,
        size: float = BODY,
        bold: bool = False,
        mono: bool = False,
        colour: str = INK,
        anchor: str = "start",
        within: tuple[float, float, float, float] | None = None,
        halo: bool = False,
    ) -> None:
        """One line. ``y`` is the baseline."""
        if not text:
            return
        extra = ""
        if within:
            extra += f' data-in="{",".join(f"{v:g}" for v in within)}"'
        if bold:
            extra += ' font-weight="650"'
        if mono:
            extra += f' font-family="{MONO}"'
        if halo:  # so that a line behind the words does not strike them through
            extra += f' stroke="{CARD}" stroke-width="6" paint-order="stroke"'
        if anchor != "start":
            extra += f' text-anchor="{anchor}"'
        self._front.append(
            f'<text x="{x:g}" y="{y:g}" font-size="{size:g}" fill="{colour}"{extra}>'
            f"{escape(text)}</text>"
        )

    def para(
        self,
        x: float,
        y: float,
        width: float,
        text: str,
        *,
        size: float = BODY,
        colour: str = INK,
        bold: bool = False,
        anchor: str = "start",
    ) -> float:
        """Wrapped text from baseline ``y``. Returns the next free baseline."""
        at = {"start": x, "middle": x + width / 2}[anchor]
        for line in wrap(text, width, size, bold=bold):
            self.text(at, y, line, size=size, colour=colour, bold=bold, anchor=anchor)
            y += size * 1.32
        return y

    def _fill(
        self,
        box: tuple[float, float, float, float],
        title: str,
        body: str,
        *,
        mono: str,
        pad: float,
        align: str,
        top: float = 0,
    ) -> None:
        """Title, body and code names, centred vertically in a box."""
        x, y, w, h = box
        rows: list[tuple[str, float, bool, bool]] = []
        room = w - 2 * pad
        if title:
            rows += [(line, BODY, True, False) for line in balance(title, room, BODY, bold=True)]
        if body:
            rows += [(line, SMALL, False, False) for line in balance(body, room, SMALL)]
        if mono:
            rows += [(line, 13, False, True) for line in mono.split("\n")]
        total = sum(size * 1.3 for _, size, _, _ in rows)
        at = y + top + (h - top - total) / 2
        for line, size, bold, code in rows:
            at += size * 1.3
            self.text(
                x + (w / 2 if align == "middle" else pad),
                at - size * 0.32,
                line,
                size=size,
                bold=bold,
                mono=code,
                colour=MUTED if code else INK,
                anchor=align,
                within=box,
            )

    # -- things ---------------------------------------------------------------

    def _shape(self, kind: str, box: tuple[float, float, float, float], body: str) -> None:
        fill, line = KINDS[kind]
        x, y, w, h = box
        self._front.append(
            f'<g data-shape="{x:g},{y:g},{w:g},{h:g}" fill="{fill}" stroke="{line}" '
            f'stroke-width="1.8" stroke-linejoin="round">{body}</g>'
        )

    def person(self, x: float, y: float, w: float, h: float, title: str, body: str = "") -> None:
        """Someone who signed in."""
        line = KINDS["person"][1]
        self._shape(
            "person",
            (x, y, w, h),
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{min(h / 2, 28):g}"/>'
            f'<circle cx="{x + 25:g}" cy="{y + h / 2 - 7:g}" r="5.5" fill="{line}" stroke="none"/>'
            f'<path d="M{x + 15:g} {y + h / 2 + 13:g}a10 11 0 0 1 20 0z" fill="{line}" '
            'stroke="none"/>',
        )
        self._fill((x + 30, y, w - 34, h), title, body, mono="", pad=10, align="start")

    def model(self, x: float, y: float, w: float, h: float, title: str, body: str = "") -> None:
        """A model, or an agent driven by one. Never trusted."""
        c = 14
        points = (
            f"{x + c:g},{y:g} {x + w - c:g},{y:g} {x + w:g},{y + h / 2:g} {x + w - c:g},{y + h:g} "
            f"{x + c:g},{y + h:g} {x:g},{y + h / 2:g}"
        )
        self._shape("model", (x, y, w, h), f'<polygon points="{points}"/>')
        self._fill((x, y, w, h), title, body, mono="", pad=20, align="middle")

    def guard(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        body: str = "",
        *,
        mono: str = "",
        align: str = "start",
    ) -> None:
        """Something the guard does. ``mono`` holds names from the code."""
        self._shape(
            "guard",
            (x, y, w, h),
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="4"/>'
            f'<rect x="{x:g}" y="{y:g}" width="7" height="{h:g}" rx="2" '
            f'fill="{KINDS["guard"][1]}" stroke="none"/>',
        )
        self._fill((x, y, w, h), title, body, mono=mono, pad=18, align=align)

    def record(self, x: float, y: float, w: float, h: float, title: str, body: str = "") -> None:
        """A system of record: yours, authoritative, outside the framework."""
        self._shape(
            "record",
            (x, y, w, h),
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="4"/>'
            f'<path d="M{x:g} {y + 11:g}h{w:g}"/>'
            f'<circle cx="{x + 9:g}" cy="{y + 5.7:g}" r="1.3"/>'
            f'<circle cx="{x + 16:g}" cy="{y + 5.7:g}" r="1.3"/>',
        )
        self._fill((x, y, w, h), title, body, mono="", pad=12, align="middle", top=11)

    def store(self, x: float, y: float, w: float, h: float, title: str, body: str = "") -> None:
        """What the framework itself keeps."""
        r = 8
        self._shape(
            "store",
            (x, y, w, h),
            f'<path d="M{x:g} {y + r:g}v{h - 2 * r:g}a{w / 2:g} {r} 0 0 0 {w:g} 0v-{h - 2 * r:g}'
            f'a{w / 2:g} {r} 0 0 0 -{w:g} 0a{w / 2:g} {r} 0 0 0 {w:g} 0"/>',
        )
        self._fill((x, y, w, h), title, body, mono="", pad=12, align="middle", top=2 * r)

    def refuse(self, x: float, y: float, w: float, h: float, title: str, body: str = "") -> None:
        """A known refusal or non-effect of the requested action. Never doubt."""
        c = 12
        points = (
            f"{x + c:g},{y:g} {x + w - c:g},{y:g} {x + w:g},{y + c:g} {x + w:g},{y + h - c:g} "
            f"{x + w - c:g},{y + h:g} {x + c:g},{y + h:g} {x:g},{y + h - c:g} {x:g},{y + c:g}"
        )
        self._shape("refuse", (x, y, w, h), f'<polygon points="{points}"/>')
        self._fill((x, y, w, h), title, body, mono="", pad=12, align="middle")

    def paper(
        self, x: float, y: float, w: float, h: float, title: str, body: str = "", *, mono: str = ""
    ) -> None:
        """A document: a receipt, a notice, a file of rules."""
        f = 14
        self._shape(
            "paper",
            (x, y, w, h),
            f'<path d="M{x:g} {y:g}h{w - f:g}l{f} {f}v{h - f:g}h-{w:g}z"/>'
            f'<path d="M{x + w - f:g} {y:g}v{f}h{f}" fill="none"/>',
        )
        self._fill((x, y, w, h), title, body, mono=mono, pad=14, align="middle")

    def zone(self, x: float, y: float, w: float, h: float, label: str, kind: str) -> None:
        """A trust boundary: a dashed area with its name at the top."""
        line = KINDS[kind][1]
        self._back.append(
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="12" '
            f'fill="{KINDS[kind][0]}" fill-opacity="0.28" stroke="{line}" stroke-width="1.6" '
            'stroke-dasharray="3 5"/>'
        )
        self.text(x + 14, y + 24, label, size=SMALL, bold=True, colour=line)

    def rule(self, y: float, *, x: float = 28, w: float = WIDTH - 56) -> None:
        """A thin divider."""
        self._back.append(f'<path d="M{x:g} {y:g}h{w:g}" stroke="{EDGE}" stroke-width="1.2"/>')

    def table(
        self,
        top: float,
        headings: Sequence[str],
        rows: Sequence[Sequence[str]],
        *,
        widths: Sequence[int],
    ) -> float:
        """Compare cases in wrapped columns. Return the next free y for a note or chart."""
        if not headings or not rows or len(headings) != len(widths):
            raise ValueError("give each column a heading and supply at least one row")
        if sum(widths) > WIDTH - 56 or min(widths) <= 16:
            raise ValueError("fit the columns inside the card with room for padding")
        y = top
        for index, row in enumerate((headings, *rows)):
            header = index == 0
            cells = [
                wrap(text, width - 16, SMALL, bold=header)
                for text, width in zip(row, widths, strict=True)
            ]
            height = 20 * max(map(len, cells)) + 16
            if index:
                self.rule(y, w=sum(widths))
            x = 28
            for lines, width in zip(cells, widths, strict=True):
                for number, line in enumerate(lines):
                    if measure(line, SMALL, bold=header) > width - 16:
                        raise ValueError(f"table cell too narrow for {line!r}")
                    self.text(x + 8, y + 23 + number * 20, line, size=SMALL, bold=header,
                              colour=MUTED if header else INK, within=(x, y, width, height))
                x += width
            y += height
        return y

    def lane(self, x: float, top: float, bottom: float) -> None:
        """The life line of one party in a journey."""
        self._back.append(
            f'<path d="M{x:g} {top:g}V{bottom:g}" stroke="{EDGE}" stroke-width="2"/>'
        )

    # -- arrows ---------------------------------------------------------------

    def arrow(
        self,
        *points: tuple[float, float],
        kind: str = "",
        dashed: bool = False,
        label: str = "",
        at: tuple[float, float] | None = None,
        anchor: str = "middle",
    ) -> None:
        """A path with a head. Dashed means the content is not trusted.

        ``label`` is placed at ``at``, the baseline of its first line.
        """
        colour = KINDS[kind][1] if kind else INK
        (px, py), (x, y) = points[-2:]
        turn = atan2(y - py, x - px)
        # Stop the line short of the tip, or its square end shows through the head.
        end = (x - 7 * cos(turn), y - 7 * sin(turn))
        path = "M" + "L".join(f"{a:.1f} {b:.1f}" for a, b in (*points[:-1], end))
        wings = [
            (x - 11 * cos(turn + d * pi / 7.5), y - 11 * sin(turn + d * pi / 7.5)) for d in (1, -1)
        ]
        head = f"{x:.1f},{y:.1f} " + " ".join(f"{a:.1f},{b:.1f}" for a, b in wings)
        dash = ' stroke-dasharray="7 5"' if dashed else ""
        self._lines.append(
            f'<path data-arrow="1" d="{path}" fill="none" stroke="{colour}" '
            f'stroke-width="2.2" stroke-linejoin="round"{dash}/>'
            f'<polygon points="{head}" fill="{colour}"/>'
        )
        if label and at:
            for index, line in enumerate(label.split("\n")):
                self.text(
                    at[0],
                    at[1] + index * SMALL * 1.28,
                    line,
                    size=SMALL,
                    colour=colour if kind else MUTED,
                    anchor=anchor,
                )

    def note(self, y: float, text: str) -> None:
        """The one sentence to take away. It ends the chart, so it sets the height."""
        self.rule(y)
        for line in balance(text, WIDTH - 56, BODY, bold=True):
            self.text(28, y + 28, line, bold=True)
            y += 21
        self.height = int(y + 28)

    # -- result ---------------------------------------------------------------

    def svg(self) -> str:
        """The finished file."""
        body = "\n".join([*self._back, *self._lines, *self._front])
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{self.height}" '
            f'viewBox="0 0 {WIDTH} {self.height}" role="img" font-family="{SANS}">\n'
            f"<title>{escape(self.question)}</title>\n<desc>{escape(self.description)}</desc>\n"
            f'<rect x="1" y="1" width="{WIDTH - 2}" height="{self.height - 2}" rx="14" '
            f'fill="{CARD}" stroke="{EDGE}" stroke-width="1.5"/>\n{body}\n</svg>\n'
        )


class Journey:
    """One real case as numbered moments, with a lane for each party.

    The guard always has the second lane, so the three industries can be compared.
    """

    def __init__(self, chart: Chart, lanes: Sequence[tuple[str, str]], top: float) -> None:
        self.chart, self.y, self._top = chart, top + 74, top
        step = (WIDTH - 40) / len(lanes)
        self.x = [20 + step * (index + 0.5) for index in range(len(lanes))]
        self._step, self._count = step, 0
        for x, (kind, name) in zip(self.x, lanes, strict=True):
            place = (x - step / 2 + 6, top, step - 12, 54, name)
            if kind == "guard":
                chart.guard(*place, align="middle")
            else:
                getattr(chart, kind)(*place)

    def send(
        self, start: int, end: int, text: str, *, dashed: bool = False, kind: str = ""
    ) -> None:
        """One party tells or asks another."""
        a, b = self.x[start], self.x[end]
        left, room = min(a, b), abs(a - b)
        lines = balance(text, max(room, self._step) - 16, SMALL)
        self.y += 22
        for line in lines:
            self.chart.text(left + max(room, self._step) / 2, self.y, line, size=SMALL,
                            anchor="middle", halo=True)
            self.y += 19
        self.y -= 8
        self.chart.arrow((a, self.y), (b, self.y), dashed=dashed, kind=kind)
        self.y += 12

    def do(
        self, lane: int, kind: str, title: str, body: str = "", *, wide: float = 1.0, h: float = 0
    ) -> None:
        """One party does something, drawn in its lane."""
        w = self._step * wide - 12
        pad = {"person": 54, "guard": 36}.get(kind, 28)
        rows = (len(balance(title, w - pad, BODY, bold=True)) if title else 0) + (
            len(balance(body, w - pad, SMALL)) if body else 0
        )
        height = h or rows * 20 + 20
        self.y += 8
        x = min(max(self.x[lane] - w / 2, 14), WIDTH - 14 - w)
        getattr(self.chart, kind)(x, self.y, w, height, title, body)
        self.y += height + 6

    def time(self, text: str) -> None:
        """Time passes."""
        self.y += 26
        self.chart.rule(self.y - 5, x=28, w=(WIDTH - 56 - measure(text, SMALL, bold=True)) / 2 - 12)
        self.chart.text(WIDTH / 2, self.y, text, size=SMALL, bold=True, colour=MUTED,
                        anchor="middle")
        self.chart.rule(self.y - 5, x=WIDTH / 2 + measure(text, SMALL, bold=True) / 2 + 12,
                        w=(WIDTH - 56 - measure(text, SMALL, bold=True)) / 2 - 12)
        self.y += 8

    def end(self) -> float:
        """Draw the lanes behind everything and return the next free y."""
        for x in self.x:
            self.chart.lane(x, self._top + 54, self.y + 6)
        return self.y + 22
