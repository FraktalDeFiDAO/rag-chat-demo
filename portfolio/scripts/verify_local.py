"""Cross-process workflow smoke test, including an actual gateway restart."""
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parents[1]
os.chdir(ROOT)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]


gateway_port,desk_port=free_port(),free_port()
while desk_port==gateway_port:desk_port=free_port()
env={**os.environ,"COPPER_PROVIDER":"extractive",**{k:secrets.token_urlsafe(32) for k in ["COPPER_AGENT_TOKEN","COPPER_REVIEW_TOKEN","COPPER_READER_TOKEN"]}}


def api(port,path,payload=None,token=None):
    headers={"Accept":"application/json"}
    if payload is not None:headers["Content-Type"]="application/json"
    if token:headers["Authorization"]="Bearer "+token
    with urlopen(Request(f"http://127.0.0.1:{port}"+path,data=json.dumps(payload).encode() if payload is not None else None,headers=headers),timeout=5) as r:return json.load(r)


def wait_ready(port,child):
    deadline=time.monotonic()+10
    while time.monotonic()<deadline:
        if child.poll() is not None:raise RuntimeError("Service exited before becoming ready")
        try:
            if api(port,"/health")["ok"]:return
        except OSError:pass
        time.sleep(.05)
    raise RuntimeError("Service did not become ready")


def stop(child):
    if child.poll() is None:child.terminate()
    try:child.wait(timeout=5)
    except subprocess.TimeoutExpired:child.kill();child.wait()


with tempfile.TemporaryDirectory() as tmp:
    children=[]
    try:
        def gateway():
            child=subprocess.Popen([sys.executable,"-m","copper.gateway","--port",str(gateway_port),"--data",tmp],env=env,stdout=subprocess.DEVNULL)
            children.append(child);wait_ready(gateway_port,child);return child
        g=gateway()
        d=subprocess.Popen([sys.executable,"-m","copper.desk","--port",str(desk_port),"--data",tmp,"--gateway",f"http://127.0.0.1:{gateway_port}"],env=env,stdout=subprocess.DEVNULL)
        children.append(d);wait_ready(desk_port,d)
        ticket=api(desk_port,"/api/tickets",{"title":"Printer offline","body":"Printer network IP address changed"})
        guidance=api(desk_port,"/api/analyze",{"ticket_id":ticket["id"]})
        assert "printer-network" in guidance["citations"]
        proposal={"ticket_id":ticket["id"],"content":guidance["answer"],"idempotency_key":"process-smoke"}
        action=api(desk_port,"/api/propose",proposal)
        assert action["state"]=="pending"
        assert api(desk_port,"/api/tickets/"+ticket["id"])["notes"]==[]
        try:api(gateway_port,"/review/pending",token=env["COPPER_AGENT_TOKEN"])
        except HTTPError as error:assert error.code==403
        else:raise AssertionError("Agent unexpectedly accessed reviewer controls")
        assert api(gateway_port,"/review/decide",{"id":action["id"],"approve":True},env["COPPER_REVIEW_TOKEN"])["state"]=="executed"
        stop(g);g=gateway()
        again=api(desk_port,"/api/propose",proposal)
        assert again["id"]==action["id"] and again["state"]=="executed"
        assert len(api(desk_port,"/api/tickets/"+ticket["id"])["notes"])==1
        result=subprocess.run([sys.executable,"-m","copper.eval","--candidate","http","--http-url",f"http://127.0.0.1:{desk_port}/api/answer","--output",str(Path(tmp)/"http-eval")],env=env,check=True,capture_output=True,text=True)
        print("Cross-process smoke passed: source retrieval, review separation, approval, restart, duplicate suppression.")
        print("HTTP evaluation:",result.stdout)
    finally:
        for child in reversed(children):stop(child)
