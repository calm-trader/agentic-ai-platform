"""The caller can tell what lint left unread."""

from dataclasses import replace
from pathlib import Path

import pytest

from causeway.lint import lint_app, lint_paths
from causeway.templates.general.app import build


def test_no_paths() -> None:
    report = lint_paths(iter(()))
    assert not report.ok and report.findings[0].rule == "CWL001"


def test_module(tmp_path: Path) -> None:
    module = tmp_path / "empty.py"
    module.write_text("")
    assert lint_paths([module], extra_outbound={"client.équipe": "CWL101"}).ok
    module.write_text("import client.équipe\nclient.équipe.send()")
    assert any(f.rule == "CWL101" for f in lint_paths(
        [module], extra_outbound={"client.équipe": "CWL101"}
    ).findings)


@pytest.mark.parametrize("name", [" ", "client ", "a..b", "class.a", "not-a.name"])
def test_prefix(name: str) -> None:
    with pytest.raises(ValueError, match=r"extra_outbound.*dotted"):
        lint_paths([__file__], extra_outbound={name: "CWL101"})
    with pytest.raises(ValueError, match=r"extra_outbound.*dotted"):
        lint_app(replace(build(), extra_outbound={name: "CWL101"}))


def test_delivery() -> None:
    def send(*args: object) -> None:
        raise AssertionError

    app = build()
    changed = replace(app, statements=(replace(app.statements[0], deliver=send),))
    files = ["src/causeway/templates/general"]
    missed = lint_app(changed, source_paths=files)
    assert any(f.rule == "CWL005" and "deliver" in f.message for f in missed.findings)
    assert lint_app(changed, source_paths=[*files, __file__]).ok


def test_reply() -> None:
    assert lint_app(build(), source_paths=["src/causeway/templates/general"]).ok


def test_limit(tmp_path: Path) -> None:
    module = tmp_path / "options.py"
    for count in (24, 25):
        source = "".join(f"def choice{i}(): pass\nchosen=choice{i}\n" for i in range(count))
        module.write_text(source + "chosen()\n")
        assert lint_paths([module]).ok == (count == 24)
        assert lint_app(build(), source_paths=[module]).ok == (count == 24)


def test_unread(tmp_path: Path) -> None:
    assert not lint_app(build(), source_paths=[tmp_path / "absent"]).ok
    bad = tmp_path / "bad.py"
    bad.write_text("def ")
    assert not lint_app(build(), source_paths=[bad]).ok


def test_two_reasons() -> None:
    from causeway.lint import LintReport, Waiver

    first, second = (Waiver("CWL206", "app.py", 3, name, True) for name in ("one", "two"))
    assert len(LintReport((), (first,)).merge(LintReport((), (second,))).waivers) == 2


def test_one_reason() -> None:
    from causeway.lint import LintReport, Waiver

    item = Waiver("CWL206", "app.py", 3, "one", True)
    report = LintReport((), (item,))
    assert report.merge(report).waivers == (item,)
