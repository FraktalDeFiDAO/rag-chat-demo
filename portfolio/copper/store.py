"""Durable local tickets, immutable action requests and atomic approvals."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .common import Problem, digest, fields, text


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS tickets(id TEXT PRIMARY KEY, project TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS notes(id TEXT PRIMARY KEY, ticket TEXT NOT NULL REFERENCES tickets(id), content TEXT NOT NULL, request TEXT UNIQUE NOT NULL);
                CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY, client TEXT NOT NULL, project TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL, args TEXT NOT NULL, state TEXT NOT NULL, expires REAL NOT NULL, result TEXT, UNIQUE(client,project,key));
                CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, client TEXT NOT NULL, project TEXT NOT NULL, event TEXT NOT NULL, request TEXT, detail TEXT NOT NULL);
            ''')
        os.chmod(self.path, 0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def log(db, client, project, event, request=None, detail=""):
        db.execute("INSERT INTO audit(at,client,project,event,request,detail) VALUES(?,?,?,?,?,?)", (time.time(), client, project, event, request, detail))

    def denied(self, client, project, reason):
        with self.connect() as db:
            self.log(db, client, project, "denied", detail=reason)

    def create_ticket(self, project, title, body):
        project, title, body = text(project, "project", 80), text(title, "title", 160), text(body, "body")
        ident = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO tickets VALUES(?,?,?,?,?)", (ident, project, title, body, time.time()))
        return self.ticket(project, ident)

    def tickets(self, project):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT id,project,title,created FROM tickets WHERE project=? ORDER BY created DESC LIMIT 100", (project,))]

    def ticket(self, project, ident):
        with self.connect() as db:
            row = db.execute("SELECT * FROM tickets WHERE project=? AND id=?", (project, ident)).fetchone()
            if row is None:
                raise Problem(404, "Ticket not found in this project")
            return {**dict(row), "notes": [dict(r) for r in db.execute("SELECT id,content FROM notes WHERE ticket=? ORDER BY rowid", (ident,))]}

    def request_note(self, client, project, args, key, ttl=900):
        fields(args, {"ticket_id", "content"})
        args = {"ticket_id": text(args["ticket_id"], "ticket_id", 80), "content": text(args["content"], "content")}
        key = text(key, "idempotency_key", 120)
        self.ticket(project, args["ticket_id"])
        fingerprint = digest(args)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM actions WHERE client=? AND project=? AND key=?", (client, project, key)).fetchone()
            if row:
                if row["fingerprint"] != fingerprint:
                    self.log(db, client, project, "idempotency_conflict", row["id"])
                    # Return an error after transaction closes, so audit is retained.
                    conflict = True
                else:
                    conflict = False
                    result = self.action_dict(row)
            else:
                conflict = False
                ident = uuid.uuid4().hex
                db.execute("INSERT INTO actions VALUES(?,?,?,?,?,?,?, ?,NULL)", (ident, client, project, key, fingerprint, json.dumps(args), "pending", time.time() + ttl))
                self.log(db, client, project, "requested", ident, fingerprint)
                result = self.action_dict(db.execute("SELECT * FROM actions WHERE id=?", (ident,)).fetchone())
        if conflict:
            raise Problem(409, "Idempotency key already belongs to a different action")
        return result

    @staticmethod
    def action_dict(row):
        return {"id": row["id"], "client": row["client"], "project": row["project"], "state": row["state"],
                "expires": row["expires"], "arguments": json.loads(row["args"]),
                "result": json.loads(row["result"]) if row["result"] else None}

    def pending(self):
        with self.connect() as db:
            return [self.action_dict(r) for r in db.execute("SELECT * FROM actions WHERE state='pending' ORDER BY rowid LIMIT 100")]

    def decide(self, ident, approve, permitted):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM actions WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise Problem(404, "Action not found")
            if row["state"] != "pending":
                return self.action_dict(row)
            state, result = "rejected", None
            if row["expires"] <= time.time():
                state = "expired"
            elif not permitted(row["client"], row["project"], "tickets_add_note"):
                state = "revoked"
            elif approve:
                args = json.loads(row["args"])
                if digest(args) != row["fingerprint"]:
                    raise Problem(409, "Action integrity check failed")
                ticket = db.execute("SELECT id FROM tickets WHERE project=? AND id=?", (row["project"], args["ticket_id"])).fetchone()
                if ticket is None:
                    raise Problem(404, "Ticket no longer exists")
                note_id = uuid.uuid4().hex
                db.execute("INSERT INTO notes VALUES(?,?,?,?)", (note_id, args["ticket_id"], args["content"], ident))
                state, result = "executed", {"note_id": note_id, "ticket_id": args["ticket_id"]}
            db.execute("UPDATE actions SET state=?,result=? WHERE id=?", (state, json.dumps(result) if result else None, ident))
            self.log(db, "reviewer", row["project"], state, ident)
            return self.action_dict(db.execute("SELECT * FROM actions WHERE id=?", (ident,)).fetchone())

    def audit(self, limit=100):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]
