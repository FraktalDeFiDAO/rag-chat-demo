"""Start both local services; credentials are generated once, never printed."""
import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
data = ROOT / "copper-data"
data.mkdir(mode=0o700, exist_ok=True)
envfile = data / "demo.env"
if not envfile.exists():
    values = {name: secrets.token_urlsafe(32) for name in ("COPPER_AGENT_TOKEN", "COPPER_READER_TOKEN", "COPPER_REVIEW_TOKEN")}
    descriptor = os.open(envfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as f:
        f.write("".join(k + "=" + v + "\n" for k, v in values.items()))
env = dict(os.environ)
for line in envfile.read_text().splitlines():
    key, value = line.split("=", 1)
    env[key] = value
children = []


def stop(*_args):
    for child in children:
        child.terminate()
    for child in children:
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    raise SystemExit(0)


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
try:
    children.append(subprocess.Popen([sys.executable, "-m", "copper.gateway"], env=env))
    deadline = time.monotonic() + 10
    while True:
        if children[0].poll() is not None:
            raise RuntimeError("Gateway exited before becoming ready")
        try:
            with urlopen("http://127.0.0.1:8792/health", timeout=1):
                break
        except OSError:
            if time.monotonic() > deadline:
                raise RuntimeError("Gateway did not become ready")
            time.sleep(.1)
    children.append(subprocess.Popen([sys.executable, "-m", "copper.desk"], env=env))
    print("Open http://127.0.0.1:8791. Reviewer credential: COPPER_REVIEW_TOKEN in copper-data/demo.env", flush=True)
    print("Offline extractive baseline selected unless COPPER_PROVIDER=openai is configured.", flush=True)
    while all(c.poll() is None for c in children):
        time.sleep(.5)
    raise RuntimeError("A service exited; inspect its error above")
finally:
    for c in children:
        if c.poll() is None:
            c.terminate()
    for c in children:
        try:
            c.wait(timeout=5)
        except subprocess.TimeoutExpired:
            c.kill()
            c.wait()

