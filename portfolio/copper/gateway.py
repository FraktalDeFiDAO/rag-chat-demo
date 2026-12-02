"""Authenticated stateless MCP/REST tool access with durable human review."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .common import Handler, Problem, credential, fields, server, text
from .retrieval import load_docs, retrieve
from .store import Store

PROTOCOL = "2025-06-18"
TOOLS = {
    "tickets_get": {"type": "object", "properties": {"project": {"type": "string"}, "ticket_id": {"type": "string"}}, "required": ["project", "ticket_id"], "additionalProperties": False},
    "notes_search": {"type": "object", "properties": {"project": {"type": "string"}, "query": {"type": "string"}}, "required": ["project", "query"], "additionalProperties": False},
    "tickets_add_note": {"type": "object", "properties": {"project": {"type": "string"}, "ticket_id": {"type": "string"}, "content": {"type": "string"}, "idempotency_key": {"type": "string"}}, "required": ["project", "ticket_id", "content", "idempotency_key"], "additionalProperties": False},
}


class Gateway:
    def __init__(self, store, docs, clients, reviewer_token):
        self.store, self.docs, self.clients = store, docs, clients
        self.reviewer_token = credential(reviewer_token, "COPPER_REVIEW_TOKEN")
        seen = {reviewer_token}
        for name, policy in clients.items():
            text(name, "client name", 80)
            token = credential(policy.get("token"), "client token")
            if token in seen:
                raise Problem(500, "Client and reviewer tokens must all be distinct")
            seen.add(token)
            if not isinstance(policy.get("projects"), list) or not policy["projects"] or not all(isinstance(x, str) for x in policy["projects"]):
                raise Problem(500, "Every client needs explicit project scopes")
            if not isinstance(policy.get("tools"), list) or any(x not in TOOLS for x in policy["tools"]):
                raise Problem(500, "Unknown or missing tool permissions")
        self.slots = threading.BoundedSemaphore(8)

    def authenticate(self, authorization, review=False):
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            raise Problem(401, "Bearer authentication required")
        token = authorization[7:]
        if not token.isascii():
            raise Problem(403, "Invalid credential")
        if review:
            if hmac.compare_digest(token, self.reviewer_token):
                return "reviewer"
        else:
            for name, p in self.clients.items():
                if hmac.compare_digest(token, p["token"]):
                    return name
        raise Problem(403, "Credential does not authorize this operation")

    def permitted(self, client, project, tool):
        p = self.clients.get(client, {})
        return project in p.get("projects", []) and tool in p.get("tools", [])

    def call(self, client, tool, args):
        if not isinstance(args, dict):
            raise Problem(400, "Tool arguments must be an object")
        project = text(args.get("project"), "project", 80)
        if not self.permitted(client, project, tool):
            self.store.denied(client, project, "tool_or_project_permission")
            raise Problem(403, "Tool or project not permitted")
        fields(args, set(TOOLS[tool]["required"]))
        if not self.slots.acquire(blocking=False):
            raise Problem(503, "Gateway concurrency limit reached")
        try:
            if tool == "tickets_get":
                result = self.store.ticket(project, text(args["ticket_id"], "ticket_id", 80))
                with self.store.connect() as db:
                    self.store.log(db, client, project, "read", detail=tool)
                return result
            if tool == "notes_search":
                result = retrieve(text(args["query"], "query"), self.docs)
                with self.store.connect() as db:
                    self.store.log(db, client, project, "read", detail=tool)
                return {"documents": result, "corpus": "shared-public-reference-documents"}
            return self.store.request_note(client, project,
                {"ticket_id": args["ticket_id"], "content": args["content"]}, args["idempotency_key"])
        finally:
            self.slots.release()

    def rpc(self, client, request):
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
        ident = request.get("id")
        if "id" in request and (isinstance(ident, bool) or not isinstance(ident, (str, int))):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request ID"}}
        method = request["method"]
        if "id" not in request:
            if method not in {"notifications/initialized", "notifications/cancelled"}:
                raise Problem(400, "Unsupported notification")
            return None
        params = request.get("params", {})
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Invalid params"}}
        try:
            if method == "initialize":
                result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "copper-access-gateway", "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [{"name": name, "description": "Queue an immutable note for human review; does not execute a write" if name == "tickets_add_note" else name.replace("_", " "), "inputSchema": schema,
                                     "annotations": {"readOnlyHint": name != "tickets_add_note", "destructiveHint": False}}
                                    for name, schema in TOOLS.items() if name in self.clients[client]["tools"]]}
            elif method == "tools/call":
                try:
                    output = self.call(client, params.get("name"), params.get("arguments", {}))
                    result = {"content": [{"type": "text", "text": json.dumps(output)}], "structuredContent": output, "isError": False}
                except Problem as exc:
                    result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            else:
                return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "Method not found"}}
            return {"jsonrpc": "2.0", "id": ident, "result": result}
        except (KeyError, TypeError, ValueError):
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Invalid params"}}


class GatewayHandler(Handler):
    def route(self, method):
        app = self.server.app
        parsed = urlparse(self.path)
        path = parsed.path
        if method == "GET" and path == "/health":
            return self.reply(200, {"ok": True, "service": "copper-access-gateway"})
        review = path.startswith("/review/")
        client = app.authenticate(self.headers.get("Authorization"), review=review)
        if path == "/mcp":
            if method == "GET":
                return self.reply(405, {"error": "This stateless server does not offer SSE"})
            version = self.headers.get("MCP-Protocol-Version")
            if version and version != PROTOCOL:
                raise Problem(400, "Unsupported MCP protocol version")
            accept = self.headers.get("Accept", "")
            if not all(x in accept for x in ("application/json", "text/event-stream")):
                raise Problem(406, "Accept must include application/json and text/event-stream")
            result = app.rpc(client, self.body())
            return self.reply(202 if result is None else 200, result)
        if method == "GET" and path == "/review/pending":
            return self.reply(200, {"actions": app.store.pending()})
        if method == "GET" and path == "/review/audit":
            return self.reply(200, {"events": app.store.audit()})
        if method == "POST" and path == "/review/decide":
            value = fields(self.body(), {"id", "approve"})
            if type(value["approve"]) is not bool:
                raise Problem(400, "approve must be boolean")
            return self.reply(200, app.store.decide(text(value["id"], "id", 80), value["approve"], app.permitted))
        if method == "POST" and path == "/tools/call":
            value = fields(self.body(), {"name", "arguments"})
            return self.reply(200, app.call(client, text(value["name"], "name", 80), value["arguments"]))
        raise Problem(404, "Route not found")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8792)
    parser.add_argument("--data", type=Path, default=Path("copper-data"))
    parser.add_argument("--docs", type=Path, default=Path(__file__).resolve().parent / "data/documents.json")
    args = parser.parse_args()
    policy_file = os.environ.get("COPPER_POLICY_FILE")
    if policy_file:
        clients = json.loads(Path(policy_file).read_text())
    else:
        clients = {"desk": {"token": os.environ.get("COPPER_AGENT_TOKEN", ""), "projects": ["support"], "tools": list(TOOLS)}}
        if os.environ.get("COPPER_READER_TOKEN"):
            clients["reader"] = {"token": os.environ["COPPER_READER_TOKEN"], "projects": ["support"], "tools": ["tickets_get", "notes_search"]}
    app = Gateway(Store(args.data / "tickets.sqlite3"), load_docs(args.docs), clients, os.environ.get("COPPER_REVIEW_TOKEN", ""))
    httpd = server(GatewayHandler, app, args.host, args.port)
    print(f"Gateway listening on {args.host}:{args.port}; reviewer controls are separate from agent tools", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()

