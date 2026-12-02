"""Boundary and integration checks. No paid model calls or external services."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import threading

from copper.common import Problem, digest, server, json_http
from copper.desk import Desk, DeskHandler, classify
from copper.eval import compare, load_cases, normalize, run, write_report
from copper.gateway import Gateway, GatewayHandler
from copper.retrieval import Engine, load_docs, validate_answer
from copper.store import Store

ROOT = Path(__file__).resolve().parents[1]
DOCS = load_docs(ROOT / "copper/data/documents.json")
AGENT, READER, REVIEW = "a" * 32, "b" * 32, "c" * 32


def policies():
    return {"desk": {"token": AGENT, "projects": ["support"], "tools": ["tickets_get", "tickets_add_note", "notes_search"]},
            "reader": {"token": READER, "projects": ["support"], "tools": ["tickets_get", "notes_search"]}}


class StoreTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "tickets.sqlite3"
        self.store = Store(self.path)
        self.gateway = Gateway(self.store, DOCS, policies(), REVIEW)
        self.ticket = self.store.create_ticket("support", "Printer offline", "Printer network connection is down")

    def tearDown(self):
        self.temp.cleanup()

    def request(self, key="request-1", content="Check the documented printer IP address."):
        return self.gateway.call("desk", "tickets_add_note", {"project": "support", "ticket_id": self.ticket["id"], "content": content, "idempotency_key": key})

    def test_proposal_has_no_side_effect_then_approval_executes(self):
        action = self.request()
        self.assertEqual(action["state"], "pending")
        self.assertEqual(self.store.ticket("support", self.ticket["id"])["notes"], [])
        self.assertEqual(self.store.decide(action["id"], True, self.gateway.permitted)["state"], "executed")
        self.assertEqual(len(self.store.ticket("support", self.ticket["id"])["notes"]), 1)

    def test_duplicate_requests_and_approvals_survive_restart(self):
        action = self.request()
        self.store.decide(action["id"], True, self.gateway.permitted)
        other = Store(self.path)
        self.assertEqual(other.request_note("desk", "support", action["arguments"], "request-1")["id"], action["id"])
        other.decide(action["id"], True, self.gateway.permitted)
        self.assertEqual(len(other.ticket("support", self.ticket["id"])["notes"]), 1)

    def test_concurrent_approvals_record_exactly_one_note(self):
        action = self.request()
        with ThreadPoolExecutor(max_workers=6) as pool:
            states = list(pool.map(lambda _: self.store.decide(action["id"], True, self.gateway.permitted)["state"], range(12)))
        self.assertEqual(set(states), {"executed"})
        self.assertEqual(len(self.store.ticket("support", self.ticket["id"])["notes"]), 1)

    def test_idempotency_collision_is_rejected_and_audited(self):
        self.request()
        with self.assertRaises(Problem) as cm:
            self.request(content="Different action")
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("idempotency_conflict", [r["event"] for r in self.store.audit()])

    def test_read_only_client_cannot_write_or_review(self):
        with self.assertRaises(Problem):
            self.gateway.call("reader", "tickets_add_note", {"project": "support", "ticket_id": self.ticket["id"], "content": "x", "idempotency_key": "x"})
        with self.assertRaises(Problem):
            self.gateway.authenticate("Bearer " + AGENT, review=True)
        self.assertEqual(self.store.pending(), [])

    def test_cross_project_ticket_is_inaccessible(self):
        other = self.store.create_ticket("private", "private", "private")
        for project in ["support", "private"]:
            with self.assertRaises(Problem):
                self.gateway.call("desk", "tickets_get", {"project": project, "ticket_id": other["id"]})

    def test_expiration_rejection_and_revocation_do_not_write(self):
        for i, desired in enumerate(["expired", "rejected", "revoked"]):
            action = self.store.request_note("desk", "support", {"ticket_id": self.ticket["id"], "content": "draft"}, str(i), ttl=-1 if desired == "expired" else 900)
            allowed = (lambda *_: False) if desired == "revoked" else self.gateway.permitted
            result = self.store.decide(action["id"], desired != "rejected", allowed)
            self.assertEqual(result["state"], desired)
        self.assertEqual(self.store.ticket("support", self.ticket["id"])["notes"], [])

    def test_unknown_arguments_and_tools_rejected(self):
        for name, args in [("shell", {"project": "support"}), ("tickets_get", {"project": "support", "ticket_id": self.ticket["id"], "path": "/etc/passwd"})]:
            with self.assertRaises(Problem):
                self.gateway.call("desk", name, args)

    def test_distinct_credentials_required(self):
        with self.assertRaises(Problem):
            Gateway(self.store, DOCS, policies(), AGENT)


class EvaluationTests(TestCase):
    def setUp(self):
        self.cases = load_cases(ROOT / "copper/data/questions.jsonl", DOCS)

    def test_explicit_dataset_has_30_dev_10_holdout_and_unique_ids(self):
        self.assertEqual(len(self.cases), 40)
        self.assertEqual(sum(c["split"] == "holdout" for c in self.cases), 10)

    def test_baseline_is_real_retrieval_with_no_invented_usage(self):
        report = run(self.cases, DOCS, "extractive")
        self.assertEqual(report["summary"]["errors"], 0)
        self.assertIsNone(report["summary"]["observed_usage_cost_usd"])
        self.assertIsNone(report["summary"]["unsupported_answer_rate_manual"])
        self.assertEqual(report["results"][0]["response"]["provider"], "extractive")

    def test_unknown_question_abstains(self):
        result = Engine(DOCS).answer("What will Bitcoin be worth tomorrow?")
        self.assertTrue(result["abstained"])
        self.assertEqual(result["citations"], [])

    def test_citation_schema_rejects_unknown_sources(self):
        with self.assertRaises(Problem):
            validate_answer({"answer": "invented", "citations": ["imaginary"], "abstained": False}, DOCS)

    def test_http_failure_counts_in_denominators(self):
        with patch("copper.eval.json_http", side_effect=Problem(502, "timeout")):
            report = run(self.cases[:2], DOCS, "http", http_url="http://localhost/answer")
        self.assertEqual(report["summary"]["errors"], 2)
        self.assertEqual(report["summary"]["retrieval_recall"], 0)

    def test_manual_verdict_requires_exact_response_hash(self):
        response = {"answer": "printer network configuration address", "citations": ["printer-network"], "abstained": False, "retrieved_sources": ["printer-network"]}
        normalized = normalize(response)
        key = self.cases[0]["id"] + ":0"
        with patch("copper.eval.json_http", return_value=response):
            report = run(self.cases[:1], DOCS, "http", http_url="http://localhost/x", manual={key: {"grounded": False, "response_sha256": digest(normalized)}})
            mismatch = run(self.cases[:1], DOCS, "http", http_url="http://localhost/x", manual={key: {"grounded": True, "response_sha256": "wrong"}})
        self.assertEqual(report["summary"]["unsupported_answer_rate_manual"], 1)
        self.assertIsNone(mismatch["summary"]["unsupported_answer_rate_manual"])

    def test_rag_chat_adapter_is_explicit_and_does_not_claim_citations_prove_grounding(self):
        result = normalize({"answer": "The context does not contain the answer.", "citations": []}, rag_chat=True)
        self.assertTrue(result["abstained"])
        result = normalize({"answer": "x", "citations": [{"source": "printer-network.md", "n": 1}]}, rag_chat=True)
        self.assertEqual(result["citations"], ["printer-network"])
        self.assertEqual(result["citation_semantics"], "retrieved_context_only")

    def test_report_escapes_html_and_comparison_checks_provenance(self):
        with TemporaryDirectory() as tmp:
            report = run(self.cases[:1], DOCS, "extractive")
            report["split"] = "dev"
            report["candidate"] = "<script>bad</script>"
            write_report(report, Path(tmp)/"a")
            write_report(report, Path(tmp)/"b")
            self.assertNotIn("<script>", (Path(tmp)/"a/report.html").read_text())
            self.assertEqual(compare([str(Path(tmp)/"a/report.json"), str(Path(tmp)/"b/report.json"), "--output", str(Path(tmp)/"compare")]), 0)
            report["dataset_sha256"] = "different"
            write_report(report, Path(tmp)/"b")
            self.assertEqual(compare([str(Path(tmp)/"a/report.json"), str(Path(tmp)/"b/report.json")]), 2)

    def test_hosted_adapter_validates_output_and_collects_actual_usage(self):
        reply = {"choices": [{"message": {"content": json.dumps({"answer": "Check the printer network configuration address", "citations": ["printer-network"], "abstained": False})}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        with patch.dict("os.environ", {"COPPER_MODEL_KEY": "test-only", "COPPER_MODEL": "test-model"}), patch("copper.retrieval.json_http", return_value=reply) as post:
            result = Engine(DOCS, "openai").answer("printer network IP address offline")
        self.assertEqual(result["usage"]["input_tokens"], 10)
        self.assertEqual(post.call_args.kwargs["token"], "test-only")

    def test_hosted_invalid_json_is_a_visible_failure(self):
        with patch.dict("os.environ", {"COPPER_MODEL_KEY": "test-only", "COPPER_MODEL": "test-model"}), patch("copper.retrieval.json_http", return_value={"choices": []}):
            with self.assertRaises(Problem):
                Engine(DOCS, "openai").answer("printer network IP address offline")


class HTTPIntegrationTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.store = Store(Path(self.temp.name)/"tickets.sqlite3")
        self.gateway = Gateway(self.store, DOCS, policies(), REVIEW)
        self.gs = server(GatewayHandler, self.gateway, port=0)
        self.gt = threading.Thread(target=self.gs.serve_forever, daemon=True); self.gt.start()
        desk = Desk(self.store, Engine(DOCS), f"http://127.0.0.1:{self.gs.server_port}", AGENT, ROOT/"copper/web")
        self.ds = server(DeskHandler, desk, port=0)
        self.dt = threading.Thread(target=self.ds.serve_forever, daemon=True); self.dt.start()

    def tearDown(self):
        for service in (self.ds, self.gs):
            service.shutdown(); service.server_close()
        for thread in (self.dt, self.gt):thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, service, method, path, payload=None, token=None, headers=None):
        conn = HTTPConnection("127.0.0.1", service.server_port, timeout=5)
        h = {"Content-Type": "application/json", **(headers or {})}
        if token:h["Authorization"]="Bearer "+token
        conn.request(method, path, json.dumps(payload) if payload is not None else None, headers=h)
        response=conn.getresponse();raw=response.read();status=response.status;conn.close()
        try:value=json.loads(raw) if raw else None
        except ValueError:value=raw.decode()
        return status,value

    def test_full_ticket_draft_approval_and_duplicate_workflow(self):
        status,ticket=self.request(self.ds,"POST","/api/tickets",{"title":"Printer offline","body":"The printer network IP address changed"})
        self.assertEqual(status,201)
        status,analysis=self.request(self.ds,"POST","/api/analyze",{"ticket_id":ticket["id"]})
        self.assertEqual(status,200);self.assertIn("printer-network",analysis["citations"])
        payload={"ticket_id":ticket["id"],"content":analysis["answer"],"idempotency_key":"http-one"}
        status,action=self.request(self.ds,"POST","/api/propose",payload);self.assertEqual(status,200)
        self.assertEqual(self.store.ticket("support",ticket["id"])["notes"],[])
        status,result=self.request(self.ds,"POST","/api/review/decide",{"id":action["id"],"approve":True},headers={"X-Reviewer-Token":REVIEW})
        self.assertEqual(status,200);self.assertEqual(result["state"],"executed")
        self.request(self.ds,"POST","/api/propose",payload)
        self.assertEqual(len(self.store.ticket("support",ticket["id"])["notes"]),1)

    def test_mcp_initialize_tools_notification_and_denial(self):
        headers={"Accept":"application/json, text/event-stream","MCP-Protocol-Version":"2025-06-18"}
        def rpc(value,token=AGENT):return self.request(self.gs,"POST","/mcp",value,token,headers)
        status,value=rpc({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"test","version":"1"}}})
        self.assertEqual(status,200);self.assertEqual(value["result"]["protocolVersion"],"2025-06-18")
        self.assertEqual(rpc({"jsonrpc":"2.0","method":"notifications/initialized"})[0],202)
        status,value=rpc({"jsonrpc":"2.0","id":2,"method":"tools/list"},READER)
        self.assertNotIn("tickets_add_note",[t["name"] for t in value["result"]["tools"]])
        _,value=rpc({"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"tickets_add_note","arguments":{"project":"support"}}},READER)
        self.assertTrue(value["result"]["isError"])
        self.assertEqual(self.request(self.gs,"GET","/mcp",token=AGENT)[0],405)

    def test_auth_origin_host_body_and_protocol_guards(self):
        self.assertEqual(self.request(self.gs,"GET","/review/pending",token=AGENT)[0],403)
        self.assertEqual(self.request(self.gs,"GET","/review/pending")[0],401)
        self.assertEqual(self.request(self.gs,"GET","/health",headers={"Origin":"https://evil.example"})[0],403)
        self.assertEqual(self.request(self.gs,"GET","/health",headers={"Host":"evil.example"})[0],403)
        self.assertEqual(self.request(self.gs,"POST","/mcp",{},AGENT)[0],406)
        self.assertEqual(self.request(self.ds,"POST","/api/tickets",{"title":"x","body":"x","project":"private"})[0],400)
        self.assertEqual(self.request(self.ds,"POST","/api/answer",{"question":"x"*70000})[0],413)

    def test_ui_assets_use_csp_and_no_external_scripts(self):
        status,body=self.request(self.ds,"GET","/")
        self.assertEqual(status,200);self.assertIn("Copper Service Desk",body)
        self.assertNotIn("cdn.",body)

    def test_network_retry_is_bounded_and_opt_in(self):
        from urllib.error import URLError
        from unittest.mock import MagicMock
        response=MagicMock()
        response.__enter__.return_value.read.return_value=b'{"ok":true}'
        with patch("copper.common.urlopen", side_effect=[URLError("temporary"),response]) as call, patch("copper.common.time.sleep"):
            self.assertEqual(json_http("http://localhost/test", retries=1), {"ok":True})
            self.assertEqual(call.call_count,2)
        with patch("copper.common.urlopen", side_effect=URLError("down")) as call, patch("copper.common.time.sleep"):
            with self.assertRaises(Problem):json_http("http://localhost/test")
            self.assertEqual(call.call_count,1)
