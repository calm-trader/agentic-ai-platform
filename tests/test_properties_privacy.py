"""Ask about one person through each public view. A hidden person leaves no hit or count."""

import ast
import random
import unittest
from dataclasses import replace
from datetime import timedelta
from itertools import product
from pathlib import Path

from causeway.adapters.mcp import CURRENT, McpServer, frame
from causeway.adapters.session import Session
from causeway.contracts.delegation import BreakGlass
from causeway.contracts.facts import FactCondition
from causeway.contracts.identity import DataClass
from causeway.contracts.judgment import Noul
from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier
from causeway.errors import ApprovalRequired, ConfigurationError, ContractViolation, PolicyDenied
from causeway.evidence import events, export_jsonl, history_for
from causeway.knowledge import SHARED, Chunk
from causeway.policy.pack import Rule, RuleEffect
from causeway.profiles import load_profile
from causeway.stores import SqliteStore
from guard_kit import (
    AUDITOR,
    CLERK,
    LEAD,
    NOTICE,
    NOW,
    READ,
    SECOND_LEAD,
    WORKLOAD,
    ToolLibrary,
    person,
)
from test_properties_sequences import STORES, opened

CHART = "read_member"
SEND = "send_notice"
CAPS = frozenset({CHART, SEND})
RULE = Rule("permission", RuleEffect.REQUIRE, capabilities=CAPS,
            facts=(FactCondition("member_in_good_standing"), FactCondition("address_confirmed")))
PAGE = Chunk("a", "visit 桜", "clinic", "1", "records", DataClass.INTERNAL, NOW,
             tenant=CLERK.tenant, subject="M-1001", read_via=CHART)
PUBLIC = replace(PAGE, id="z", text="visit guide", tenant=SHARED, subject=None, read_via=None)


class Clinic(ToolLibrary):
    def fetch(self, request):
        self.order.append(request.name)
        if request.subject != PAGE.subject:
            return None
        return super().fetch(request)


def mcp(desk, who, subject, key):
    session = Session(who, WORKLOAD, "lending", capabilities=CAPS, subject=subject, id=key)
    server = McpServer(desk.platform, session)
    try:
        request = frame(dict(jsonrpc="2.0", id=1, method="tools/call", params={
            "name": CHART, "arguments": {"member_id": subject}, "_meta": {
                "io.modelcontextprotocol/protocolVersion": CURRENT,
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        }))
        return server.answer(request)["result"]["structuredContent"]
    finally:
        server.close()


class TestPrivacy(unittest.TestCase):
    def test_treating(self):
        with opened(STORES[0], rules=(RULE,)) as (desk, _):
            run = desk.run()
            pages = desk.platform.retrieval
            pages.ingest(PUBLIC)
            for i in range(10000):
                pages.ingest(replace(PAGE, id=str(i)))
            before = desk.library.fact_calls
            self.assertEqual(len(run.retrieve("visit").chunks), 5)
            self.assertEqual(desk.library.fact_calls - before, 2)
            self.assertTrue(run.act(CHART, READ).output)
            self.assertEqual(desk.run(LEAD).retrieve("guide").chunks, (PUBLIC,))

    def test_source(self):
        with opened(STORES[0]) as (desk, _):
            for page in (replace(PAGE, read_via=None), replace(PAGE, read_via="missing"),
                         replace(PAGE, read_via=SEND), replace(PAGE, subject="wrong")):
                with self.assertRaisesRegex(ConfigurationError, "registered subject read"):
                    desk.platform.retrieval.ingest(page)

    def test_roads(self):
        for store in STORES:
            rng = random.Random(105)
            def cleared(cap):
                if cap.id == SEND:
                    return replace(cap, destinations={NOTICE["channel"]: DataClass.REGULATED,
                                                      "member-portal": DataClass.REGULATED})
                return cap

            clinic = Clinic()
            with opened(store, library=clinic, rules=(RULE,), change=cleared) as (desk, path):
                pages = desk.platform.retrieval
                pages.ingest(PAGE)
                pages.ingest(PUBLIC)
                settings = list(product((False, True), repeat=4))
                rng.shuffle(settings)
                for i, (role, team, consent, stopped) in enumerate(settings):
                    who = person(f"staff-{rng.randrange(100)}", "clerk" if role else "helper")
                    desk.library.facts.update(member_in_good_standing=team,
                                              address_confirmed=consent)
                    desk.store.set_switch("domain:lending", off=stopped, by="ops", reason="test")
                    allowed = role and team and consent and not stopped
                    answers = []
                    for subject in (["M-1001"] if allowed else ["M-1001", "M-9999"]):
                        clinic.order = []
                        run = desk.run(who, subject=subject)
                        result = run.retrieve("visit", limit=1)
                        self.assertEqual(result.chunks, (PAGE if allowed else PUBLIC,))
                        self.assertEqual(result.withheld, 0)
                        helper = run.spawn(capabilities=frozenset({CHART}))
                        self.assertEqual(helper.retrieve("visit", limit=1).chunks, result.chunks)
                        with run.limited_to(frozenset({SEND})):
                            self.assertEqual(run.retrieve("visit").chunks, (PUBLIC,))
                        with self.assertRaises(PolicyDenied) as denied:
                            pages.reviewed(PAGE.citation() if subject == PAGE.subject else "absent",
                                           tenant=who.tenant, purpose="lending", now=desk.now)
                        try:
                            chart = run.act(CHART, {"member_id": subject})
                            self.assertTrue(allowed and chart.output)
                            text = ""
                        except PolicyDenied as exc:
                            self.assertFalse(allowed)
                            text = str(exc)
                        try:
                            message = desk.run(who, subject=subject)
                            message.act(SEND, dict(NOTICE, member_id=subject),
                                        key=f"k-{i}-{subject}")
                        except ApprovalRequired as wait:
                            self.assertTrue(allowed)
                            item = desk.platform.approvals.look(wait.approval_id, reader=LEAD,
                                                               reason="review")
                            self.assertTrue(item.packet.preview)
                        except PolicyDenied:
                            self.assertFalse(allowed)
                        else:
                            self.fail("message bypassed review")
                        reply = mcp(desk, who, subject, f"pipe-{i}-{subject}")
                        self.assertEqual(reply["status"] == "done", allowed, reply)
                        views = [e.payload for e in desk.store.events(run_id=run.run_id)
                                 if e.event_type == events.RETRIEVAL_PERFORMED]
                        with self.assertRaisesRegex(ContractViolation, "no authority"):
                            run.report(reader=who)
                        self.assertTrue(run.report(reader=AUDITOR).custody)
                        answers.append((result.as_state(), str(denied.exception), text, views,
                                        clinic.order,
                                        [line.summary for line in run.report().lines],
                                        {k: v for k, v in reply.items() if k != "action_id"}))
                    self.assertEqual(answers[0], answers[-1])
                # This is an operator copy. Open telemetry must contain neither
                # the private text nor the citation, even for the allowed case.
                target = path.with_suffix(".jsonl")
                export_jsonl(desk.store, target, reader=AUDITOR.id, reason="check privacy")
                ledger = target.read_text()
                self.assertNotIn(PAGE.text, ledger)
                self.assertNotIn(PAGE.citation(), ledger)

    def test_sample_roads(self):
        """Try every subject-bound example with the right tool but no job on the team."""
        from apps.benefits_casework import app as benefits
        from apps.client_service import app as bank
        from apps.patient_access import app as clinic

        from causeway.adapters.tools import dispatch, tool_name
        from causeway.sdk import Platform

        for app, absent in ((clinic, "PT-9999"), (bank, "cust-999"), (benefits, "CLM-99999")):
            spec = app.build()
            platform = Platform.build(spec)
            self.addCleanup(platform.close)
            examples = [sample for sample in spec.samples if sample.subject]
            self.assertTrue(examples)
            for sample in examples:
                cap = platform.registry.get(sample.capability)
                field = cap.bindings.subject
                self.assertTrue(field)
                who = replace(sample.principal, roles=frozenset({"visitor"}))
                answers = []
                for subject in (sample.subject, absent):
                    run = platform.begin(principal=who, purpose=sample.purpose, subject=subject,
                                         workload=WORKLOAD, capabilities=frozenset({cap.id}))
                    args = {**sample.arguments, field: subject}
                    reply = dispatch(run, tool_name(cap.id), args, "request")
                    self.assertEqual(reply.get("code"), "not_permitted", (cap.id, reply))
                    answers.append({k: v for k, v in reply.items() if k != "action_id"})
                self.assertEqual(*answers)

    def test_handover(self):
        with opened(STORES[0], rules=(RULE,)) as (desk, _):
            desk.platform.retrieval.ingest(PAGE)
            run = desk.run()
            run.remember("entry", run.retrieve("visit").chunks[0].text)
            self.assertIsNotNone(run.recall("entry"))
            child = run.spawn(capabilities=frozenset({SEND}))
            question = {"q": Noul("Should a reviewer read it?")}
            desk.library.facts["address_confirmed"] = False
            self.assertFalse(run.retrieve("visit").chunks)
            with self.assertRaises(PolicyDenied):
                run.act(CHART, READ)
            for reader in (run, child):
                self.assertEqual(reader.recall("entry").value, PAGE.text)
                reader.ask(PAGE.text, question, risk_tier=RiskTier.R1_INTERNAL_READ)
            self.assertIsNone(desk.run().recall("entry"))

    def test_fulfilled(self):
        approval = Obligation.REQUIRE_HUMAN_APPROVAL
        dual = Obligation.REQUIRE_DUAL_CONTROL
        for store, duty in product(STORES, (None, approval, dual, Obligation.RECORD_DISCLOSURE)):
            rule = replace(RULE, obligations=frozenset([duty] if duty else []))
            with opened(store, rules=(rule,)) as (desk, _):
                desk.platform.retrieval.ingest(PAGE)
                run = desk.run()
                if duty in (approval, dual):
                    _, pause = desk.approved(CHART, READ, run=run)
                    if duty == dual:
                        desk.vote(pause.approval_id, SECOND_LEAD)
                    receipt = desk.resume(pause)
                else:
                    receipt = run.act(CHART, READ)
                note = f"Tools out {receipt.output['tools_out']}"
                run.remember("entry", note)
                helper = run.spawn(capabilities=frozenset({CHART}))
                question = {"q": Noul("Should a reviewer read it?")}
                for reader in (run, helper):
                    self.assertEqual(reader.recall("entry").value, note)
                    reader.ask(note, question, risk_tier=RiskTier.R1_INTERNAL_READ)
                self.assertEqual(bool(run.retrieve("visit").chunks), duty is None)

    def test_review(self):
        with opened(STORES[0]) as (desk, _):
            glass = BreakGlass("The cellar is flooding", CLERK.id, desk.now + timedelta(hours=1))
            _, pause = desk.waiting(SEND, NOTICE, run=desk.run(emergency=glass))
            desk_service = desk.platform.approvals
            reader = person("m-01001", "lead")
            self.assertFalse(desk_service.pending(reader=reader))
            with self.assertRaisesRegex(ContractViolation, "reader refused"):
                desk_service.look(pause.approval_id, reader=reader, reason="review")
            desk.vote(pause.approval_id)
            desk.resume(pause)
            desk.wait(hours=2)
            other = replace(CLERK, id=CLERK.id.upper(), authenticated_at=desk.now)
            with self.assertRaisesRegex(ContractViolation, "emergency|was due"):
                desk.run(other, emergency=replace(glass, declared_by=other.id,
                                                  review_by=desk.now + timedelta(hours=1)))

    def test_parties(self):
        def change(cap):
            if cap.id != SEND:
                return cap
            letter = replace(cap.arguments[-1], names_party=True)
            def disclose(intent, grant):
                return replace(cap.handler(intent, grant), disclosed=("reference",))

            return replace(cap, arguments=(*cap.arguments[:-1], letter), handler=disclose)

        tell = Rule("tell", RuleEffect.REQUIRE, capabilities=frozenset({SEND}),
                    obligations=frozenset({Obligation.RECORD_DISCLOSURE}))
        profile = load_profile("general")
        profile = replace(profile, retention=tuple(replace(r, days=1) for r in profile.retention))
        for store in STORES:
            with opened(store, change=change, rules=(tell,), profile=profile) as (desk, path):
                run, wait = desk.waiting(SEND, NOTICE)
                self.assertFalse(desk.platform.approvals.pending(reader=person("l-01", "lead")))
                desk.vote(wait.approval_id)
                desk.resume(wait)
                run.end()
                signer = desk.platform.signer

                def disclosures(source, subject, tenant=CLERK.tenant, signer=signer):
                    ref = events.subject_ref(signer, tenant=tenant, subject=subject)
                    return [h for h in history_for(source, ref) if "disclosed" in h.kind]

                primary = disclosures(desk.store, "M-1001")
                self.assertEqual(len(primary), 1)
                for name in ("m-01001", "L-1", "l-0001"):
                    self.assertEqual(disclosures(desk.store, name), primary)
                self.assertFalse(disclosures(desk.store, "L-1", "other"))
                self.assertFalse(disclosures(desk.store, "L-2"))
                desk.wait(days=4000)
                desk.store.dispose(before=NOW + timedelta(days=1),
                                   retention_class=desk.profile.default_retention,
                                   authority="records")
                with self.assertRaisesRegex(ContractViolation, "disposed"):
                    desk.store.protected(primary[0].protected_ref, reader=LEAD, reason="account")
                self.assertEqual(disclosures(desk.store, "l-01"), primary)
                if store is SqliteStore:
                    with store(path, clock=lambda: desk.now) as second:
                        self.assertEqual(disclosures(second, "l-01"), primary)

    def test_connections(self):
        """A new caller cannot bypass the policy on the way to a personal page.

        The last edges are operator views. They must use the recorded answer,
        with the reader check for their own job. They cannot read the index.
        """
        root = Path(__file__).resolve().parents[1] / "src/causeway"
        edges = {
            "gateway/transaction_guard": {
                "_page_rule": "_precheck_policy _gather_facts _may_know _discharge_obligations",
                "_decide_without_model": "_may_know",
                "_decide_with_signals": "_may_know",
                "_recheck_world": "_gather_facts _may_know",
                "_may_know": "evaluate",
                "_require_approval": "_preview prepare",
            },
            "knowledge/retrieval": {
                "ingest": "_rule",
                "_prepare": "open_envelope rule _permitted _may_read _countable",
                "reviewed": "reviewed_page",
            },
            "knowledge/memory": {"read": "_current"},
            "sdk/run": {"retrieve": "_prepare commit_read", "report": "report_for custody",
                        "spawn": "attenuate", "_act": "submit"},
            "sdk/speech": {"resolve": "reviewed_page"},
            "sdk/platform": {"custody": "check custody", "why": "check_reader protected"},
            "human/decisions": {"pending": "_allowed", "case_visible": "_allowed",
                                "look": "_check_reader", "tally": "_check_reader",
                                "_check_reader": "_allowed", "_allowed": "_named"},
            "gateway/model_gateway": {"_prepare": "authenticate _choose"},
            "evidence/replay": {"history_for": "snapshot access hold_target"},
            "evidence/export": {"export_jsonl": "snapshot publish"},
            "cli/check": {"custody": "sign_in custody", "evidence_export": "export_jsonl"},
            "cli/act": {"_approve": "pending look"},
            "adapters/mcp": {"_call": "dispatch"},
            "adapters/tools": {"_dispatch": "act"},
        }
        for module, required in edges.items():
            tree = ast.parse((root / (module + ".py")).read_text())
            for name, expected in required.items():
                nodes = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                         and n.name == name and ast.unparse(n.body[-1]) != "..."]
                self.assertTrue(nodes, (module, name))
                for node in nodes:
                    calls = {ast.unparse(n.func).split(".")[-1] for n in ast.walk(node)
                             if isinstance(n, ast.Call)}
                    self.assertFalse(set(expected.split()) - calls, (module, name, expected, calls))
        # A second reader of the raw index would avoid all these paths.
        readers = set()
        for path in root.rglob("*.py"):
            source = path.read_text()
            if "_chunks" in source:
                readers.update((path.name, node.name) for node in ast.walk(ast.parse(source))
                               if isinstance(node, ast.FunctionDef) and any(
                                   isinstance(n, ast.Attribute) and n.attr == "_chunks"
                                   for n in ast.walk(node)))
        self.assertEqual(readers, {("retrieval.py", n) for n in ("__init__", "ingest", "_prepare")})
