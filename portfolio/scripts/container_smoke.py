"""Build the actual Compose images and verify approval/restart behavior in CI."""
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
runtime = "docker" if shutil.which("docker") else "podman" if shutil.which("podman") else None
if runtime is None:
    raise SystemExit("Docker or Podman is required for the container check")
command = [runtime, "compose", "-p", "copper-portfolio-check", "-f", str(ROOT/"compose.yaml")]
env = {**os.environ, **{k: secrets.token_urlsafe(32) for k in ("COPPER_AGENT_TOKEN", "COPPER_READER_TOKEN", "COPPER_REVIEW_TOKEN")}, "COPPER_PROVIDER": "extractive"}


def api(port, path, body=None, token=None):
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    request = Request(f"http://127.0.0.1:{port}"+path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def ready(port):
    deadline = time.monotonic()+60
    while time.monotonic()<deadline:
        try:
            if api(port, "/health")["ok"]:
                return
        except OSError:
            pass
        time.sleep(.3)
    raise RuntimeError(f"Service on port {port} did not become ready")


try:
    subprocess.run(command+["up", "--build", "-d"],env=env,check=True)
    ready(8792);ready(8791)
    ticket=api(8791,"/api/tickets",{"title":"Printer offline","body":"The printer network IP address changed"})
    answer=api(8791,"/api/analyze",{"ticket_id":ticket["id"]})
    assert "printer-network" in answer["citations"]
    args={"project":"support","ticket_id":ticket["id"],"content":answer["answer"],"idempotency_key":"container-check"}
    action=api(8792,"/tools/call",{"name":"tickets_add_note","arguments":args},env["COPPER_AGENT_TOKEN"])
    assert action["state"]=="pending"
    before=api(8792,"/tools/call",{"name":"tickets_get","arguments":{"project":"support","ticket_id":ticket["id"]}},env["COPPER_AGENT_TOKEN"])
    assert before["notes"]==[]
    approved=api(8792,"/review/decide",{"id":action["id"],"approve":True},env["COPPER_REVIEW_TOKEN"])
    assert approved["state"]=="executed"
    subprocess.run(command+["restart","gateway"],env=env,check=True)
    ready(8792)
    repeated=api(8792,"/tools/call",{"name":"tickets_add_note","arguments":args},env["COPPER_AGENT_TOKEN"])
    assert repeated["id"]==action["id"] and repeated["state"]=="executed"
    after=api(8792,"/tools/call",{"name":"tickets_get","arguments":{"project":"support","ticket_id":ticket["id"]}},env["COPPER_AGENT_TOKEN"])
    assert len(after["notes"])==1
    print("Container integration passed: retrieval, pending review, approval, restart, duplicate suppression.")
finally:
    subprocess.run(command+["down","-v"],env=env,check=False)

