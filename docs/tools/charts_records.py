"""Evidence, recovery and operations."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

from draw import MUTED, SMALL, Chart, Journey

from causeway.contracts.store import ActionStatus
from causeway.errors import PublicCode
from causeway.evidence import events
from causeway.stores import _rules, _sql


def evidence() -> Chart:
    c = Chart(
        "Which history does an anchor cover?",
        "A clinic read leaves a proposal, decision, start and result. An anchor taken at "
        "the start covers all earlier links. Later events and working rows need other checks.",
    )
    c.zone(28, 68, 356, 334, "Covered with all earlier links", "store")
    links = (events.ACTION_PROPOSED, events.POLICY_EVALUATED, events.ACTION_STARTED,
             events.ACTION_SUCCEEDED)
    for i, link in enumerate(links):
        if link not in events.OPEN_FIELDS:
            raise ValueError(f"missing event definition for {link}")
        y = 114 + 100 * i
        c.paper(48, y, 316, 64, link)
        if i:
            c.arrow((206, y - 36), (206, y - 2))
    c.store(416, 90, 276, 100, "Protected detail", "The event holds a reference and digest.")
    c.arrow((364, 146), (414, 146))
    c.guard(416, 220, 276, 68, "Check the chain", "Sign the head at the start.")
    c.arrow((364, 346), (398, 346), (398, 254), (414, 254))
    c.arrow((554, 288), (554, 312))
    c.paper(416, 314, 276, 64, "Anchor kept elsewhere", "Position, hash and time")
    c.text(206, 506, "Later result outside this anchor", anchor="middle", colour=MUTED)
    c.store(416, 410, 276, 102, "Working rows", "Actions and approvals sit outside the chain.")
    c.note(536, "The anchor can still match if the later result is missing.")
    return c


def crash() -> Chart:
    c = Chart(
        "Which interruptions look the same?",
        "Before and after a lender records a loan, the store may show the same start. "
        "Recovery marks it unknown. Check the loan before trying again.",
    )
    c.guard(28, 70, 254, 60, "Propose a loan")
    c.store(28, 200, 254, 78, ActionStatus.STARTED.value, "Commit the start.")
    c.record(28, 348, 254, 78, "Lending desk", "Record the loan.")
    c.store(28, 496, 254, 78, ActionStatus.SUCCEEDED.value, "Save a verified result.")
    for top in (130, 278, 426):
        c.arrow((64, top), (64, top + 68))
        c.text(84, top + 40, "If stopped here", size=SMALL, colour=MUTED)
        c.arrow((208, top + 35), (320, top + 35))
    c.refuse(322, 122, 370, 86, "No start yet", "If still proposed, recovery denies it.")
    c.zone(322, 264, 370, 244, "Same start, different outside facts", "store")
    c.guard(340, 296, 334, 74, f"Recover as {ActionStatus.UNKNOWN.value}",
            "Keep the key and check the loan.")
    c.arrow((507, 370), (507, 398))
    c.record(340, 400, 334, 86, "Lending desk", "Look up the original key. Do not lend again.")
    c.arrow((282, 548), (320, 548))
    c.paper(322, 522, 370, 56, "After commit, read the receipt.")
    end = c.table(600, ("Lookup for this loan", "Next step"), [
        ("No loan, no contrary reply", "Record non-delivery and release the key."),
        ("Loan found", "Verify it. A failed check leaves it unverified."),
        ("Cannot tell", "Keep the outcome open."),
    ], widths=(242, 422))
    c.note(end + 8, "A lost reply alone never gives permission to try again.")
    return c


def incident() -> Chart:
    c = Chart(
        "What is the first safe move for each symptom?",
        "Stop harmful starts, hold disputed records and check a worker before marking "
        "its action unknown. A partial list needs an item count before any new proposal.",
    )
    for i, (symptom, title, body) in enumerate((
        ("Harmful request", "Stop matching starts", "Choose the narrowest switch that covers it."),
        ("Disputed history", "Preserve the run", "Place a hold and secure the outside records."),
        ("Start without a result", "Find the worker", "Wait if it may still act. Confirm a stop."),
        ("List stopped", "Find the first unchecked item", "Compare verified loans with delivery."),
        ("Vote from an old build", "Check the action", "Resolve any start before a new vote."),
    )):
        y = 72 + i * 106
        c.paper(28, y, 232, 86, symptom)
        c.arrow((260, y + 43), (310, y + 43))
        c.person(312, y, 380, 86, title, body)
    c.note(604, "If several apply, contain harm and preserve evidence first.")
    return c


def audit_export() -> Chart:
    c = Chart(
        "What should the independent reader compare?",
        "Obtain the public key and signed anchor independently of the open export. "
        "A consistent shorter file fails if it ends before the signed position.",
    )
    j = Journey(c, [("person", "Custodian"), ("guard", "Evidence tools"),
                    ("person", "Auditor")], 68)
    j.send(0, 2, "Establish the public key through a trusted route.")
    j.send(0, 1, "Request an anchor.")
    j.send(1, 0, "Return a signed head.")
    j.send(0, 2, "Supply the anchor from separate custody.")
    j.time("Later, the chain may have grown")
    j.send(0, 1, "Request the export with a name and reason.")
    j.do(1, "guard", "Check the store", "Record the request before writing the file.", wide=1.4)
    j.send(1, 2, "Whole open export", dashed=True)
    j.do(2, "person", "Check the file", "Recompute every link and compare the header.", wide=1.4)
    j.do(2, "person", "Check the anchor", "Verify the signature. Find that hash at that position.",
         wide=1.4)
    j.send(2, 0, "Report a missing position or a different hash.")
    c.note(j.end(), "A matching header alone cannot expose a rebuilt shorter file.")
    return c


_START = ("nonces", "former_keys", "votes", "actions", "approvals", "action_parties",
          "events", "protected")
_RETENTION = ("runs", "run_labels", "run_classes", "switches", "holds", "settings")


def _tables() -> dict[str, str]:
    """Read the primary keys and refuse a missing, repeated or unassigned table."""
    with closing(sqlite3.connect(":memory:")) as db:
        for statement in _sql.SCHEMA:
            db.execute(statement)
        actual = sorted(row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ))
        expected = sorted((*_START, *_RETENTION))
        if actual != expected:
            raise ValueError(f"store maps list {expected}, schema has {actual}")
        links = sorted(
            (name, row[3], row[2], row[4])
            for name in actual
            for row in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (name,))
        )
        drawn = [
            (name, "action_id", "actions", "action_id")
            for name in ("nonces", "action_parties", "former_keys", "approvals")
        ]
        drawn.extend([
            ("votes", "approval_id", "approvals", "approval_id"),
            ("protected", "ref", "events", "protected_ref"),
        ])
        if links != sorted(drawn):
            raise ValueError(f"update the store links for {links}")
        keys = {}
        for name in actual:
            columns = db.execute("SELECT name FROM pragma_table_info(?) WHERE pk > 0 ORDER BY pk",
                                 (name,))
            keys[name] = ", ".join(row[0] for row in columns)
        return keys


def store_start() -> Chart:
    keys = _tables()
    c = Chart(
        "Which tables point to an action?",
        "Foreign keys point to actions, approvals and events. Code matches events to "
        "actions by action_id. Some events have no action.",
    )
    c.text(28, 79, "Arrows point to the referenced row. Each table shows its primary key.")
    for x, name in ((28, "nonces"), (244, "former_keys"), (476, "action_parties")):
        width = 216 if name == "former_keys" else 200
        key = f"Key {keys[name]}" if keys[name] else "No primary key"
        c.store(x, 98, width, 104, name, key)
        c.arrow((x + 44, 202), (x + 44, 264), label="action_id",
                at=(x + 58, 239), anchor="start")
    c.store(28, 266, 664, 88, "actions", f"Key {keys['actions']}. Unique action_id")
    c.store(28, 428, 304, 94, "approvals", f"Key {keys['approvals']}. Unique approval_id")
    c.arrow((74, 428), (74, 355), label="action_id", at=(90, 397), anchor="start")
    c.store(388, 428, 304, 94, "events", f"Key {keys['events']}. Unique protected_ref")
    c.arrow((434, 428), (434, 355), label="action_id by code only",
            at=(450, 397), anchor="start")
    c.store(28, 594, 304, 88, "votes", f"Key {keys['votes']}")
    c.arrow((74, 594), (74, 523), label="approval_id", at=(90, 564), anchor="start")
    c.store(388, 594, 304, 88, "protected", f"Key {keys['protected']}")
    c.arrow((434, 594), (434, 523), label="ref to protected_ref", at=(450, 564), anchor="start")
    c.note(702, "SQLite enforces each arrow except the one marked “by code only”.")
    return c


def store_retention() -> Chart:
    keys = _tables()
    c = Chart(
        "How does the store find a run and its holds?",
        "Code joins events, actions, checkpoints and read marks by run id. Holds can name "
        "a run directly or match a subject through events. Switches and settings are separate.",
    )
    for x, name in ((28, "run_labels"), (256, "runs"), (484, "run_classes")):
        c.store(x, 68, 208, 94, name, f"Key {keys[name]}")
        c.arrow((x + 104, 162), (x + 104, 206))
    c.guard(28, 208, 664, 74, "Match run_id in code",
            "A run may have actions and read marks before its first checkpoint.")
    c.store(28, 340, 288, 98, "actions", f"Key {keys['actions']}. Read run_id.")
    c.store(404, 340, 288, 98, "events", f"Key {keys['events']}. Read run_id and subject_ref.")
    for x in (172, 548):
        c.arrow((x, 340), (x, 284))
    c.store(28, 492, 288, 102, "holds", f"Key {keys['holds']}")
    c.arrow((316, 570), (548, 570), (548, 440), label="Subject target", at=(450, 552))
    c.arrow((316, 522), (360, 522), (360, 284))
    c.text(345, 470, "Run target", anchor="end", colour=MUTED)
    c.rule(616)
    c.text(28, 650, "Store-wide lookups use their own keys.", bold=True)
    c.store(28, 674, 288, 88, "switches", f"Key {keys['switches']}")
    c.store(404, 674, 288, 88, "settings", f"Key {keys['settings']}")
    c.note(784, "None of these links requires a saved checkpoint or a foreign key.")
    return c


def release_overlap() -> Chart:
    c = Chart(
        "Which rules may start an effect now?",
        "For an unchanged name the incoming release sets the deadline. Restarting an old "
        "worker does not extend it. A start already committed can finish later.",
    )
    start = datetime(2026, 1, 1, tzinfo=UTC)
    cutoff = start + timedelta(minutes=30)
    old = {"release": "old", "agent_version": "a"}
    new = {"release": "new", "agent_version": "b"}
    first = _rules.next_release(None, old)
    current = _rules.next_release(first, new)
    overlap = _rules.next_release(first, {**new, "old_workers_until": cutoff.isoformat()})
    restarted = _rules.next_release(overlap, old)

    def permission(release: _rules.Release, at: datetime) -> str:
        permitted = [name for name in ("old", "new") if release.allows(name, at)]
        return " and ".join(permitted).capitalize() + " rules may start work."

    c.paper(174, 68, 372, 84, "New release takes over",
            "Same capability name, different rules")
    for x in (214, 506):
        c.arrow((x, 152), (x, 196))
    c.guard(28, 198, 304, 92, "Default cutoff", permission(current, start))
    c.guard(388, 198, 304, 92, "Overlap begins", permission(overlap, start))
    c.arrow((180, 290), (180, 338))
    c.refuse(28, 340, 304, 98, "Old worker blocked",
             f"The caller sees {PublicCode.NOT_PERMITTED}. The protected reason is stale_code.")
    c.arrow((540, 290), (540, 338))
    c.guard(388, 340, 304, 98, "Old worker restarts",
            permission(restarted, cutoff - timedelta(seconds=1)))
    c.arrow((540, 438), (540, 486))
    c.store(388, 488, 304, 94, "Before the cutoff",
            "An old worker commits a start.")
    c.arrow((540, 582), (540, 650))
    c.rule(616, w=450)
    c.text(28, 600, "At the cutoff", bold=True)
    c.guard(28, 652, 304, 94, "New starts", permission(restarted, cutoff))
    c.record(388, 652, 304, 94, "Earlier start",
             "The outside call can still finish.")
    c.note(770, "The store checks renamed and retired capabilities even during overlap.")
    return c


def backup_restore() -> Chart:
    c = Chart(
        "When can a restored copy take work?",
        "Copy into a temporary file. Stop starts in the copy and verify it. Restore to a "
        "clean name, compare outside effects and enable only after resolving the gap.",
    )
    j = Journey(c, [("person", "Operator"), ("guard", "Backup tool"),
                    ("store", "Copy")], 68)
    j.send(0, 1, "Choose a clean name.")
    j.send(1, 2, "Copy into .part")
    j.do(2, "store", "Read the head", "Save the position before the stop.", h=96)
    j.do(2, "store", "Switch all off", "Append the stop.", h=86)
    j.send(1, 2, "Check the chain and give the copy its name.")
    j.send(1, 0, "Report the snapshot head or chain damage.")
    j.time("Only use an intact backup for this drill")
    j.send(0, 1, "Stop workers. Copy again to a clean name.")
    j.send(1, 2, "Copy, stop, check and name the restored file.")
    j.do(0, "person", "Compare the gap", "Check anchors, later effects and limits.", wide=1.4)
    j.send(0, 2, "After review, anchor and explicitly enable work.")
    c.note(j.end(), "A copy cannot tell you which payments went out after it was taken.")
    return c


def disposal() -> Chart:
    c = Chart(
        "When can an action lose its details?",
        "A minimum age, settlement, review and holds govern eligibility. Redaction "
        "preserves history and tags. Readers can delay file cleanup. Copies remain separate.",
    )
    for i, (question, answer, shape, stop) in enumerate((
        ("Does the schedule allow the cutoff?", "Use the installed class schedule.",
         c.refuse, "No or unknown. Refuse this disposal."),
        ("Did the action settle before it?", "Check the settlement time.",
         c.store, "No. Keep the action and its detail."),
        ("Held or still due for review?", "Check the run and emergency review.",
         c.store, "Yes. Keep the action and its detail."),
        ("Missing tags still needed?", "Check limits and address history.",
         c.refuse, "Yes. Roll back the disposal."),
    )):
        y = 70 + 116 * i
        c.guard(28, y, 380, 86, question, answer)
        c.arrow((408, y + 43), (456, y + 43))
        shape(458, y, 234, 86, "", stop)
        c.arrow((218, y + 86), (218, y + 114))
    c.store(28, 534, 380, 94, "Clear eligible content", "Keep events, decisions and known tags.")
    c.arrow((218, 628), (218, 658))
    c.guard(28, 660, 380, 86, "Finish file cleanup", "If readers delay it, later writes try again.")
    c.person(458, 534, 234, 212, "Separate duty",
             "Find backups and exports. Apply their schedules and holds separately.")
    c.note(770, "A cleared action can still count toward a limit.")
    return c


CHARTS = (
    ("l4-evidence", evidence),
    ("l4-crash", crash),
    ("incident", incident),
    ("audit-export", audit_export),
    ("store-start", store_start),
    ("store-retention", store_retention),
    ("release-overlap", release_overlap),
    ("backup-restore", backup_restore),
    ("disposal", disposal),
)
