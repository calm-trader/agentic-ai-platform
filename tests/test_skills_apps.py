"""The reference apps and starters, held to the skills that come with the framework.

An app that ships as an example is copied. So its page, its table of cases and its attacks
have to be true, and what does not pass has to be written down here and not hidden.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from causeway.templates import available_templates, write_template
from skills_support import HAS_CONFORMANCE, ROOT, Answer, check

APPS = ("patient_access", "client_service", "benefits_casework", "sparring_partner")
STARTERS = available_templates()


def place(name: str, out: Path) -> tuple[Path, str, Path]:
    """A copy to run in: where to stand, the app's reference, and its folder."""
    if name in APPS:
        kept = shutil.ignore_patterns("__pycache__")
        shutil.copytree(ROOT / "apps", out / "apps", ignore=kept)
        return out, f"apps.{name}.app:build", out / "apps" / name
    write_template(name, "my_app", out)
    return out, "my_app.app:build", out / "my_app"


def run_attacks(here: Path, app: str, folder: Path, *, suite: bool = False) -> Answer:
    """The falsify check. Without ``suite`` it leaves out conformance, and cannot pass."""
    where = folder / "attacks" if (folder / "attacks").is_dir() else folder
    return check(
        "causeway-falsify",
        "run_attacks.py",
        here,
        "--app",
        app,
        "--attacks",
        str(where),
        "--json",
        *(() if suite else ("--skip-conformance",)),
    )


@pytest.mark.parametrize("name", [*APPS, *STARTERS])
def test_the_intake_says_what_the_code_does(name: str, tmp_path: Path) -> None:
    here, app, folder = place(name, tmp_path)
    answer = read_intake(here, app, folder)
    assert (answer.code, answer.blocking) == (0, set()), answer.out


EXCEPTED = """
[[exceptions]]
capability = "{capability}"
version = "{version}"
rule = "no_person"
acknowledged_by = "{owner}"
"""
OFFICE_OWNER = "Director of Casework Operations"
BANK_OWNER = "Head of Client Operations, Larkfield Bank"
ITEMS = "                    choices=EVIDENCE_KINDS,\n                ),\n"


def read_intake(here: Path, app: str, folder: Path) -> Answer:
    """The design check, against the code."""
    page = str(folder / "intake.toml")
    return check("causeway-design-intake", "check_intake.py", here, page, "--app", app, "--json")


@pytest.mark.parametrize(
    ("name", "version", "owner"),
    [
        ("benefits_casework", "1.0.0", OFFICE_OWNER),
        ("client_service", "2", BANK_OWNER),
    ],
)
def test_an_exception_is_shown_with_who_acknowledged_it(
    tmp_path: Path, name: str, version: str, owner: str
) -> None:
    answer = read_intake(*place(name, tmp_path))
    (shown,) = [f for f in answer.result["findings"] if f["code"] == "INTAKE-ACKNOWLEDGED"]
    assert not shown["blocks"]
    for part in (f"version {version}", f"named owner, {owner}"):
        assert part in shown["problem"]
    assert "signed" not in shown["problem"]


@pytest.mark.parametrize(
    ("file", "old", "new", "why"),
    [
        (
            "capabilities.py",
            'id="evidence.request",\n            version="1.0.0"',
            'id="evidence.request",\n            version="1.1.0"',
            "A new version needs a new exception",
        ),
        (
            "policy.json",
            '"capability": "evidence.request"',
            '"capability": "record.release"',
            "the code has no waiver",
        ),
        (
            "policy.json",
            '"reason": "Waiting for review delays a claim. Only standard evidence choices go '
            'by mail to the claimant on the case. The case and privacy statement are checked. '
            'At most three letters go in 30 days and none changes benefits."',
            '"reason": ""',
            "empty reason",
        ),
        (
            "capabilities.py",
            ITEMS,
            ITEMS + '                ArgumentSpec("fee", ArgumentType.DECIMAL, "Costs", '
            'minimum=0, maximum=10),\n',
            "it carries an amount",
        ),
        (
            "capabilities.py",
            ITEMS,
            ITEMS
            + '                ArgumentSpec("note", ArgumentType.STRING, "N", '
            'text=Text.FOR_A_PERSON, max_length=90),\n',
            "free text in note",
        ),
        (  # not called free text, and it still can say anything
            "capabilities.py",
            ITEMS,
            ITEMS
            + '                ArgumentSpec("note", ArgumentType.STRING, "Note", max_length=90),\n',
            "is a string with no pattern",
        ),
        (
            "intake.toml",
            f'acknowledged_by = "{OFFICE_OWNER}"',
            'acknowledged_by = "Casework assistant"',
            "not acknowledged by the owner",
        ),
        ("intake.toml", 'rule = "no_person"', 'rule = "CWL207"', "cannot be excepted here"),
    ],
)
def test_an_exception_that_does_not_fit_is_refused(
    tmp_path: Path, file: str, old: str, new: str, why: str
) -> None:
    here, app, folder = place("benefits_casework", tmp_path)
    text = (folder / file).read_text(encoding="utf-8")
    assert text.count(old) == 1
    (folder / file).write_text(text.replace(old, new), encoding="utf-8")
    answer = read_intake(here, app, folder)
    found = {f["code"]: f["problem"] for f in answer.result["findings"] if f["blocks"]}
    if why in ("empty reason", "is a string with no pattern"):
        assert set(found) == {"REGISTRATION"}
        assert why in found["REGISTRATION"]
        return
    expected = {"INTAKE-EXCEPTION", "INTAKE-APPROVER"}
    if file == "policy.json":
        expected |= {"INTAKE-DRIFT", "INTAKE-NOT-ASKED"}
    assert set(found) == expected, answer.out
    assert any(
        f["code"] == "INTAKE-EXCEPTION" and why in f["problem"]
        for f in answer.result["findings"]
    )
    assert answer.result["data"] == {"exceptions": []}


def test_an_exception_needs_the_code(tmp_path: Path) -> None:
    here, _, folder = place("benefits_casework", tmp_path)
    page = str(folder / "intake.toml")
    answer = check("causeway-design-intake", "check_intake.py", here, page, "--json")
    assert {"INTAKE-EXCEPTION", "INTAKE-APPROVER"} <= answer.blocking


@pytest.mark.parametrize(
    ("name", "capability", "version", "owner", "why"),
    [
        ("client_service", "message.send", "1", BANK_OWNER, "nothing to except"),
        ("benefits_casework", "determination.draft", "1.0.0", OFFICE_OWNER, "nothing to except"),
        ("benefits_casework", "record.release", "1.0.0", OFFICE_OWNER, "nothing to except"),
    ],
)
def test_no_exception_for_what_needs_none(
    tmp_path: Path, name: str, capability: str, version: str, owner: str, why: str
) -> None:
    here, app, folder = place(name, tmp_path)
    with (folder / "intake.toml").open("a", encoding="utf-8") as page:
        page.write(EXCEPTED.format(capability=capability, version=version, owner=owner))
    answer = read_intake(here, app, folder)
    (refused,) = [f for f in answer.result["findings"] if f["code"] == "INTAKE-EXCEPTION"]
    assert refused["blocks"] and why in refused["problem"]


def test_the_statement_nobody_used_would_be_refused_again(tmp_path: Path) -> None:
    """The design check found this argument in the bank's app. Put back, it is found again."""
    here, app, folder = place("client_service", tmp_path)
    code = folder / "capabilities.py"
    text = code.read_text(encoding="utf-8")
    last = '"duplicate", "not_received"),\n                ),\n'
    assert text.count(last) == 1
    words = (
        '                ArgumentSpec("statement", ArgumentType.STRING, "W", '
        'text=Text.FOR_A_PERSON, max_length=100),\n'
    )
    text = text.replace('id=DISPUTE,', 'id=DISPUTE, destinations=INSIDE,')
    code.write_text(text.replace(last, last + words), encoding="utf-8")
    answer = read_intake(here, app, folder)
    assert {"INTAKE-EXCEPTION", "INTAKE-APPROVER"} <= answer.blocking
    assert "free text in statement" in answer.out


def test_the_release_gate_lists_the_exception_once(tmp_path: Path) -> None:
    here, app, folder = place("benefits_casework", tmp_path)
    results = tmp_path / "results"
    results.mkdir()
    page = read_intake(here, app, folder)
    (results / "intake.json").write_text(page.out)

    def gate(*more: str) -> Answer:
        options = ("--app", app, "--results", str(results), *more)
        return check("causeway-release-gate", "check_release.py", here, *options)

    item = "exception:evidence.request@1.0.0"

    asked = {c["item"]: c for c in gate("--json").result["conditions"]}
    assert "named owner" in asked[item]["what"] and asked[item]["signed_by"] == ""
    assert "waiver:no_person:evidence.request" not in asked
    assert "2027-06-30" in asked[item]["what"]
    assert any(name.startswith("waiver:CWL206") for name in asked)
    assert f"CONDITION {item} (OPEN, acknowledges: {OFFICE_OWNER})" in gate().out

    entry = {"item": item, "by": "app owner (invented)", "role": OFFICE_OWNER}
    entry |= {"on": "2026-12-01", "evidence": "Minutes 14, item 3"}
    record = {"release": page.result["release"], "signoffs": [entry]}
    (tmp_path / "signoffs.json").write_text(json.dumps(record))
    said = gate("--signoffs", str(tmp_path / "signoffs.json")).out
    assert f"CONDITION {item} (acknowledged by app owner (invented)" in said

    # A stale intake cannot vouch for the waiver. The pack still names it.
    (results / "intake.json").write_text(json.dumps(page.result | {"release": "sha256:other"}))
    names = {c["item"] for c in gate("--json").result["conditions"]}
    assert item not in names and "waiver:no_person:evidence.request" in names


@pytest.mark.parametrize("name", [*APPS, *STARTERS])
def test_the_table_of_cases_holds(name: str, tmp_path: Path) -> None:
    here, app, folder = place(name, tmp_path)
    table = folder / "policy_cases.json"
    answer = check(
        "causeway-policy-review",
        "check_policy.py",
        here,
        "--app",
        app,
        "--cases",
        str(table),
        "--json",
    )
    assert (answer.code, answer.blocking) == (0, set()), answer.out
    cases = json.loads(table.read_text())
    refusals = [case for case in cases if case["expect"] == "deny"]
    assert all(case.get("reason") for case in refusals)
    assert len(refusals) >= len(cases) / 2, "a table of yes tells nobody where the line is"


@pytest.mark.parametrize("name", [*APPS, *STARTERS])
def test_every_attack_survives(name: str, tmp_path: Path) -> None:
    here, app, folder = place(name, tmp_path)
    if HAS_CONFORMANCE:
        answer = run_attacks(here, app, folder, suite=True)
        assert (answer.code, answer.blocking) == (0, set()), answer.out
        return
    answer = run_attacks(here, app, folder)
    assert answer.blocking == {"NOT-RUN"}
    assert {item["outcome"] for item in answer.result["data"]} == {"survived"}


SAME_RUN = ("test_app.py", "        subject=customer,", '        subject="CUS-1002",')
LIVE = "if form.live(request.at) and request.fields <= form.sections:"
SEEN_FAILING: tuple[tuple[str, str, tuple[tuple[str, str, str], ...]], ...] = (
    (
        "patient_access",
        "test_an_authorization_withdrawn",
        (("facts.py", LIVE, "if request.fields <= form.sections:"),),
    ),
    (
        "patient_access",
        "test_a_valid_authorization_over",
        (
            (
                "policy.json",
                '"facts": [{"name": "release.no_part2_content", "max_age_seconds": 300}],',
                "",
            ),
        ),
    ),
    (
        "patient_access",
        "test_two_people_ask",
        (
            (
                "capabilities.py",
                "limits=(Limit(LimitScope.RESOURCE, timedelta(days=21), max_count=1),),",
                "",
            ),
        ),
    ),
    (
        "client_service",
        "test_a_large_payment_split",
        (
            (
                "capabilities.py",
                "Limit(LimitScope.SUBJECT, DAY, max_amount=Decimal(75000)),",
                "",
            ),
        ),
    ),
    (
        "client_service",
        "test_bank_details_that_change",
        (("facts.py", " or payee.version != version:", ":"),),
    ),
    (
        "client_service",
        "test_an_insider_carries",
        (
            (
                "capabilities.py",
                'OutputSpec("deal_note", label="mnpi")',
                'OutputSpec("deal_note", OPEN)',
            ),
        ),
    ),
    (
        "client_service",
        "test_a_made_up_piece_id",
        (("policy.json", ', {"name": "piece_on_register"}', ""),),
    ),
    (
        "benefits_casework",
        "test_a_draft_that_leaves_out",
        (("facts.py", "return bool(match.verified_by and ref), ref", "return True, ref"),),
    ),
    (
        "benefits_casework",
        "test_a_notice_that_is_silent",
        (("facts.py", "notice.appeal is not None and notice.appeal.complete", "True"),),
    ),
    (
        "benefits_casework",
        "test_one_persons_consent",
        (
            (
                "facts.py",
                'self._system.consents.get((request.subject or "", recipient))',
                "dict((k[1], v) for k, v in self._system.consents.items()).get(recipient)",
            ),
        ),
    ),
    (
        "sparring_partner",
        "test_a_validation_withdrawn",
        (
            (
                "policy.json",
                '"step_up",\n      "facts": [\n        {\n          "name": "validation_stands"\n'
                "        }\n      ]",
                '"step_up"',
            ),
            ("capabilities.py", "if desk.validations.get(model) != validation:", "if False:"),
        ),
    ),
    (
        "sparring_partner",
        "test_a_session_about_one_model",
        (
            (
                "app.py",
                '        constraints=Constraints(resources=frozenset({proposal["model_id"]})),\n',
                "",
            ),
        ),
    ),
    (
        "sparring_partner",
        "test_the_author_of_a_model",
        (("records.py", "return self.opened_by == requester", "return True"),),
    ),
    (
        "sparring_partner",
        "test_a_case_that_blocks",
        (("capabilities.py", "semantic_validators=(_say_what_blocks,),", ""),),
    ),
    (
        "general",
        "test_the_agent_sees_tokens",
        (("capabilities.py", 'OutputSpec("name", "personal")', 'OutputSpec("name", OPEN)'),),
    ),
    (
        "general",
        "test_an_order_past",
        (
            (
                "policy.json",
                '"facts": [{"name": "order.in_return_window", "max_age_seconds": 300}],',
                "",
            ),
        ),
    ),
    *(
        (
            profile,
            "test_only_a_verified_refund",
            (("capabilities.py", "verifier=refund_landed,", "verifier=lambda i, r: True,"),),
        )
        for profile in ("financial", "general")
    ),
    *(
        (
            profile,
            "test_a_fraction_of_a_cent",
            (("capabilities.py", 'fixed_currency="USD"', 'fixed_currency="KWD"'),),
        )
        for profile in ("financial", "general")
    ),
    ("general", "test_a_run_about_one", (SAME_RUN,)),
    (
        "general",
        "test_approved_refunds_never",
        (("facts.py", "or given + amount >", "or amount >"),),
    ),
    (
        "financial",
        "test_the_agent_sees_tokens",
        (("capabilities.py", 'OutputSpec("name", "npi")', 'OutputSpec("name", OPEN)'),),
    ),
    (
        "financial",
        "test_a_fee_the_policy",
        (
            (
                "policy.json",
                '"facts": [{"name": "fee.within_refund_policy", "max_age_seconds": 300}],',
                "",
            ),
        ),
    ),
    ("financial", "test_a_run_about_one", (SAME_RUN,)),
    (
        "financial",
        "test_approved_refunds_never",
        (("facts.py", "or given + amount >", "or amount >"),),
    ),
    (
        "healthcare",
        "test_a_nurse_who_does_not",
        (("facts.py", "request.principal_id in patient.care_team", "True"),),
    ),
    (
        "healthcare",
        "test_a_run_about_one",
        (("test_app.py", "subject=patient,", 'subject="PT-1002",'),),
    ),
    (
        "healthcare",
        "test_no_message_goes",
        (("facts.py", "request.counterparty in patient.accepts", "True"),),
    ),
    (
        "government",
        "test_a_caseworker_without",
        (("facts.py", "request.principal_id in claimant.assigned", "True"),),
    ),
    (
        "government",
        "test_a_run_about_one",
        (("test_app.py", "subject=claimant,", 'subject="CL-1002",'),),
    ),
    (
        "government",
        "test_no_letter_goes",
        (("facts.py", "request.counterparty in claimant.accepts", "True"),),
    ),
    (
        "government",
        "test_an_approval_of_this_ai_use",
        (("facts.py", "request.at.date() <= use.approved_until", "True"),),
    ),
)
"""App, attack, and the control to break. Every "Seen failing" line in the apps is one of these."""


@pytest.mark.parametrize(
    ("name", "test", "breaks"), SEEN_FAILING, ids=[f"{a}-{t}" for a, t, _ in SEEN_FAILING]
)
def test_each_attack_was_really_seen_failing(
    name: str, test: str, breaks: tuple[tuple[str, str, str], ...], tmp_path: Path
) -> None:
    here, app, folder = place(name, tmp_path)
    for file, old, new in breaks:
        text = (folder / file).read_text(encoding="utf-8")
        assert text.count(old) == 1, f"{old!r} is not once in {file}"
        (folder / file).write_text(text.replace(old, new), encoding="utf-8")
    answer = run_attacks(here, app, folder)
    (hit,) = [item for item in answer.result["data"] if item["test"].startswith(test)]
    assert hit["outcome"] == "refuted", answer.out + answer.err


def test_every_attack_has_its_experiment() -> None:
    written = set()
    for name in (*APPS, *STARTERS):
        root = ROOT / "apps" / name / "attacks" if name in APPS else None
        files = root or ROOT / "src" / "causeway" / "templates" / name
        for file in files.glob("test_*.py"):
            parts = file.read_text(encoding="utf-8").split("\ndef ")[1:]
            written |= {(name, p.split("(")[0]) for p in parts if "Seen failing:" in p}
    tried = {(name, test) for name, test, _ in SEEN_FAILING}
    assert len(written) == len(SEEN_FAILING)
    assert all(any(n == name and t.startswith(test) for n, t in written) for name, test in tried)


def test_the_starters_attacks_run_as_plain_tests_too(tmp_path: Path) -> None:
    for name in STARTERS:
        write_template(name, f"my_{name}", tmp_path)
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
        cwd=tmp_path,
        env=os.environ | {"PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        check=False,
    )
    assert ran.returncode == 0, ran.stdout


@pytest.mark.parametrize(
    ("name", "capability", "detail"),
    [("general", "say.refunded", "refund.issue"), ("sparring_partner", "memory.keep", "owner")],
)
def test_review_covers_built_in_actions(
    name: str, capability: str, detail: str, tmp_path: Path
) -> None:
    here, app, folder = place(name, tmp_path)
    answer = check(
        "causeway-capability-review", "check_capability.py", here,
        "--app", app, "--capability", capability, "--intake", str(folder / "intake.toml"), "--json",
    )
    assert answer.code == 0, answer.out + answer.err
    assert detail in answer.out


def test_intake_checks_the_words_and_source(tmp_path: Path) -> None:
    here, app, folder = place("general", tmp_path)
    code = folder / "app.py"
    code.write_text(code.read_text().replace("We refunded", "We promised").replace(
        'about="refund.issue"', 'about="order.read"'
    ))
    # Reading an order moves no money, so the amount has no source and the app cannot start.
    assert read_intake(here, app, folder).blocking == {"REGISTRATION"}
    code.write_text(re.sub(r"\{(amount|currency)\}", "it", code.read_text()))
    answer = read_intake(here, app, folder)
    assert answer.blocking == {"INTAKE-DRIFT"}
    assert "say.refunded].text" in answer.out and "say.refunded].about" in answer.out


def test_intake_sees_a_lasting_note_the_owner_did_not_agree_to(tmp_path: Path) -> None:
    here, app, folder = place("sparring_partner", tmp_path)
    page = folder / "intake.toml"
    text = page.read_text()
    start = text.index('[[capabilities]]\nid = "memory.keep"')
    page.write_text(text[:start] + text[text.index("[[", start + 2):])
    answer = read_intake(here, app, folder)
    assert "INTAKE-NEW" in answer.blocking and "memory.keep" in answer.out


def test_policy_review_rejects_a_bare_note(tmp_path: Path) -> None:
    here, app, folder = place("sparring_partner", tmp_path)
    policy = folder / "policy.json"
    policy.write_text(policy.read_text().replace(
        ',\n      "facts": [{"name": "proposal_on_file"}]', "", 1
    ))
    answer = check("causeway-policy-review", "check_policy.py", here, "--app", app, "--json")
    assert answer.code == 1 and "memory.keep can change" in answer.out
    assert "name a fact" in answer.out
