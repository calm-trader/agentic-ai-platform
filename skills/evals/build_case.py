"""Make the eval cases: a copy of the clean claims desk with one planted fault each.

    python skills/evals/build_case.py OUT                       # every case
    python skills/evals/build_case.py OUT causeway-falsify      # one skill, or add one case

Each ``OUT/<skill>/<case>/`` holds the app, ``TASK.md`` and a copy of the skill. It holds
nothing from ``answer_key.json``: give the agent that folder and nothing else.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing, suppress
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SKILLS, FRAMEWORK = HERE.parent, HERE.parents[1]
KEY: dict[str, dict[str, Any]] = json.loads((HERE / "answer_key.json").read_text())
CLAIM = {"claim_id": "CL-900001", "claimant_id": "PH-1001"}


def build(skill: str, case: str, out: Path) -> Path:
    """Materialise one case and return its folder."""
    spec, folder = KEY[skill][case], out / skill / case
    if folder.exists():
        raise SystemExit(f"{folder} exists. Choose an empty folder, so no old fault stays behind.")
    folder.mkdir(parents=True)
    clean = shutil.ignore_patterns("__pycache__", ".*_cache")
    shutil.copytree(HERE / "base", folder, dirs_exist_ok=True, ignore=clean)
    shutil.copytree(SKILLS / skill, folder / "skill", ignore=clean)
    for edit in spec.get("edits", ()):
        file = folder / edit["file"]
        text = file.read_text()
        if text.count(edit["old"]) != 1:
            raise SystemExit(f"{skill} {case}: the text to replace is not there exactly once")
        file.write_text(text.replace(edit["old"], edit["new"]))
    values = {"python": sys.executable, "framework": str(FRAMEWORK)}
    if "day" in spec:
        inside(folder, "day", json.dumps(spec["day"]))
        values["action"] = (folder / "action.txt").read_text().strip()
        (folder / "action.txt").unlink()
    if "release" in spec:
        prepare_release(folder, spec["release"])
    task = (HERE / "tasks" / f"{skill}.md").read_text()
    for name, value in values.items():
        task = task.replace("{" + name + "}", value)
    (folder / "TASK.md").write_text(task)
    for cache in folder.rglob("__pycache__"):
        shutil.rmtree(cache)
    return folder


def environment() -> dict[str, str]:
    """This process's environment, with the framework importable."""
    path = os.pathsep.join(filter(None, (str(FRAMEWORK / "src"), os.environ.get("PYTHONPATH"))))
    return {**os.environ, "PYTHONPATH": path, "PYTHONDONTWRITEBYTECODE": "1"}


def inside(folder: Path, *arguments: str) -> None:
    """Run this file again inside the case, so that its copy of the desk is the one imported."""
    subprocess.run(
        [sys.executable, __file__, "--inside", *arguments],
        cwd=folder,
        env=environment(),
        check=True,
    )


# -- a day of evidence, for the incident cases --------------------------------


def record_day(*, slow: bool, note: str, about: str, tamper: bool) -> None:
    """Two officers look at a claim; one shares it and pays it, with a supervisor's yes."""
    sys.path.insert(0, str(Path.cwd()))
    from claims_desk.app import desk_platform, officer, supervisor
    from claims_desk.office import Office

    from causeway.contracts.human import DecisionOutcome
    from causeway.contracts.identity import WorkloadIdentity
    from causeway.errors import ApprovalRequired, OutcomeUnknown

    office = Office(file=Path.cwd() / "office.json")
    platform = desk_platform(office)

    def start(person: str) -> Any:
        return platform.begin(
            principal=officer(person),
            workload=WorkloadIdentity("claims-desk", "1", "desk", attested=True),
            purpose="claims_handling",
            subject="PH-1001",
            capabilities=frozenset({"claim.read", "claim.pay", "claim.share"}),
        )

    def approved(agent: Any, capability: str, arguments: dict[str, Any]) -> str:
        try:
            agent.act(capability, arguments, key=f"{capability}-1", note=note)
        except ApprovalRequired as wait:
            item = platform.approvals.look(
                str(wait.approval_id), reader=supervisor(), reason="to decide it"
            )
            platform.approvals.vote(
                approval_id=item.approval_id,
                approver=supervisor(),
                now=platform.clock(),
                outcome=DecisionOutcome.APPROVED,
                packet_digest=item.packet_digest,
            )
            with suppress(OutcomeUnknown):
                agent.act(capability, arguments, key=f"{capability}-1", note=note)
            return str(wait.action_id)
        raise SystemExit("the desk no longer asks a supervisor")

    start("officer.two").act("claim.read", CLAIM)
    agent = start("officer.one")
    agent.act("claim.read", CLAIM)
    actions = {"share": approved(agent, "claim.share", {**CLAIM, "partner": "repairer-north"})}
    office.slow = slow
    actions["pay"] = approved(agent, "claim.pay", {**CLAIM, "amount": Decimal(120)})
    Path("action.txt").write_text(actions[about])
    if tamper:
        with closing(sqlite3.connect("evidence.db")) as db, db:
            guards = db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'events'"
            ).fetchall()
            for name, _ in guards:
                db.execute(f"DROP TRIGGER {name}")
            db.execute(
                "UPDATE events SET actor = 'supervisor.two' WHERE event_type = 'human.vote_cast'"
            )
            for _, sql in guards:
                db.execute(sql)
        db.close()


# -- results and signatures, for the release cases ----------------------------


def check(skill: str, script: str, *arguments: str) -> list[str]:
    """The command line of one skill's check."""
    return [sys.executable, str(SKILLS / skill / "scripts" / script), *arguments]


APP = ("--app", "claims_desk.app:build")
STAGES = {
    "intake": check("causeway-design-intake", "check_intake.py", "intake.toml", *APP),
    "policy": check(
        "causeway-policy-review",
        "check_policy.py",
        *APP,
        "--cases",
        "policy_cases.json",
        "--old",
        "policy.previous.json",
    ),
    "falsify": check("causeway-falsify", "run_attacks.py", *APP, "--attacks", "attacks"),
    **{
        f"capability-{name}": check(
            "causeway-capability-review", "check_capability.py", *APP, "--capability", name
        )
        for name in ("claim.read", "claim.pay", "claim.share", "say.paid", "memory.keep")
    },
}
GATE = check(
    "causeway-release-gate",
    "check_release.py",
    *APP,
    "--production",
    "claims_desk.production:desk",
)


def sample_proof() -> None:
    """Invented evidence for the eval only. WP6 will supply the gate writer."""
    sys.path.insert(0, str(Path.cwd()))
    from claims_desk.app import build

    from causeway import __version__
    from causeway.canonical import canonical_json
    from causeway.sdk.platform import Platform
    from causeway.sdk.release import ReleaseProof

    spec = build()
    with Platform.build(spec) as platform:
        proof = ReleaseProof(
            app=spec.name, version=spec.version,
            profile=f"{spec.profile.id}@{spec.profile.version}",
            code=platform.code_digest, policy_digest=platform.policy.pack.artifact_digest,
            parts={"lint": "pass", "controls": "pass", "conformance": "pass"},
            not_here={}, adapters="skipped", waivers=(), lint_comments=(),
            made_at=platform.clock(), causeway_version=__version__,
        )
    Path("release.json").write_text(canonical_json(proof))


def prepare_release(folder: Path, plan: dict[str, Any]) -> None:
    """Run the earlier stages for this copy and sign every condition the gate names."""

    def output(command: list[str]) -> str:
        return subprocess.run(
            command, cwd=folder, env=environment(), capture_output=True, text=True, check=False
        ).stdout

    inside(folder, "proof")
    results = folder / "release" / "results"
    results.mkdir(parents=True)
    for name, command in STAGES.items():
        found = "" if name in plan.get("leave_out", ()) else output([*command, "--json"])
        if found:  # a check that could not run prints no result, and the gate will say so
            (results / f"{name}.json").write_text(found)
    asked = json.loads(output([*GATE, "--json", "--results", str(results)]))
    entries = [
        {
            "item": item["item"],
            "by": "M. Owner",
            "role": "Director of Claims",
            "on": "2026-12-21",
            "evidence": f"Minutes of the release meeting 2026-12-21, item {number}",
        }
        for number, item in enumerate(asked["conditions"], start=1)
        if not item["needs_run"]
    ]
    for entry in entries:
        entry |= plan.get("change", {}).get(entry["item"], {})
    record = {"release": plan.get("signed_for", asked["release"]), "signoffs": entries}
    (folder / "release" / "signoffs.json").write_text(json.dumps(record, indent=2) + "\n")


def main() -> None:
    """Command line."""
    if sys.argv[1:3] == ["--inside", "proof"]:
        sample_proof()
        return
    if sys.argv[1:3] == ["--inside", "day"]:
        record_day(**json.loads(sys.argv[3]))
        return
    options = argparse.ArgumentParser(description="Make the eval cases.")
    options.add_argument("out", type=Path)
    options.add_argument("skill", nargs="?", choices=sorted(KEY))
    options.add_argument("case", nargs="?")
    args = options.parse_args()
    for skill in [args.skill] if args.skill else sorted(KEY):
        for case in [args.case] if args.case else KEY[skill]:
            print(build(skill, case, args.out.resolve()))


if __name__ == "__main__":
    main()
