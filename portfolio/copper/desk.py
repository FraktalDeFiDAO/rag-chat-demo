"""Support tickets, grounded draft answers and a human approval queue."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlparse

from .common import Handler, Problem, credential, fields, json_http, server, text
from .retrieval import Engine, load_docs
from .store import Store


def classify(question: str) -> dict:
    words = question.lower()
    category = next((name for name, terms in {
        "printing": ("printer", "printing", "fax", "toner"),
        "network": ("network", "wifi", "wi-fi", "internet", "ethernet"),
        "accounts": ("password", "login", "account", "mfa"),
        "workstation": ("laptop", "computer", "disk", "backup"),
    }.items() if any(t in words for t in terms)), "unclassified")
    return {"category": category, "priority": "review_urgently" if any(t in words for t in ("compromised", "ransomware", "smoke", "burning")) else "normal",
            "method": "explicit-keyword-rules-v1", "requires_review": True}


class Desk:
    def __init__(self, store, engine, gateway, token, web):
        self.store, self.engine = store, engine
        self.gateway, self.token, self.web = gateway.rstrip("/"), credential(token, "COPPER_AGENT_TOKEN"), web

    def tool(self, name, arguments):
        return json_http(self.gateway + "/tools/call", {"name": name, "arguments": {"project": "support", **arguments}}, token=self.token, retries=2)

    def review(self, route, token, payload=None):
        token = text(token, "reviewer token", 500)
        return json_http(self.gateway + "/review/" + route, payload, token=token, retries=2)


class DeskHandler(Handler):
    def route(self, method):
        app = self.server.app
        path = urlparse(self.path).path
        if method == "GET" and path in {"/", "/app.js", "/style.css"}:
            filename, content_type = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}[path]
            data = (app.web / filename).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
            return
        if method == "GET" and path == "/health":
            return self.reply(200, {"ok": True, "provider": app.engine.provider, "gateway": "configured"})
        if method == "GET" and path == "/api/tickets":
            return self.reply(200, {"tickets": app.store.tickets("support")})
        if method == "POST" and path == "/api/tickets":
            value = fields(self.body(), {"title", "body"})
            return self.reply(201, app.store.create_ticket("support", value["title"], value["body"]))
        if method == "POST" and path == "/api/answer":
            value = fields(self.body(), {"question"})
            return self.reply(200, app.engine.answer(value["question"]))
        if method == "GET" and path.startswith("/api/tickets/"):
            ident = text(path.removeprefix("/api/tickets/"), "ticket ID", 80)
            return self.reply(200, app.tool("tickets_get", {"ticket_id": ident}))
        if method == "POST" and path == "/api/analyze":
            value = fields(self.body(), {"ticket_id"})
            ticket = app.tool("tickets_get", {"ticket_id": value["ticket_id"]})
            question = ticket["title"] + "\n" + ticket["body"]
            result = app.engine.answer(question)
            return self.reply(200, {**result, "classification": classify(question), "ticket_id": ticket["id"]})
        if method == "POST" and path == "/api/propose":
            value = fields(self.body(), {"ticket_id", "content", "idempotency_key"})
            return self.reply(200, app.tool("tickets_add_note", value))
        if path in {"/api/review/pending", "/api/review/audit", "/api/review/decide"}:
            route = path.rsplit("/", 1)[1]
            if (route == "decide" and method != "POST") or (route != "decide" and method != "GET"):
                raise Problem(405, "Method not allowed")
            payload = self.body() if route == "decide" else None
            return self.reply(200, app.review(route, self.headers.get("X-Reviewer-Token", ""), payload))
        raise Problem(404, "Route not found")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--data", type=Path, default=Path("copper-data"))
    parser.add_argument("--docs", type=Path, default=Path(__file__).resolve().parent / "data/documents.json")
    parser.add_argument("--provider", choices=["extractive", "openai"], default=os.environ.get("COPPER_PROVIDER", "extractive"))
    parser.add_argument("--gateway", default=os.environ.get("COPPER_GATEWAY_URL", "http://127.0.0.1:8792"))
    args = parser.parse_args()
    app = Desk(Store(args.data / "tickets.sqlite3"), Engine(load_docs(args.docs), args.provider), args.gateway,
               os.environ.get("COPPER_AGENT_TOKEN", ""), Path(__file__).resolve().parent / "web")
    httpd = server(DeskHandler, app, args.host, args.port)
    print(f"Service Desk listening on {args.host}:{args.port}; provider={args.provider}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
