"""Export this corpus for the existing TypeScript Markdown/pgvector ingester."""
import argparse
import json
import re
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("destination", type=Path)
args = parser.parse_args()
docs = json.loads((Path(__file__).resolve().parents[1] / "copper/data/documents.json").read_text())
args.destination.mkdir(parents=True, exist_ok=True)
for doc in docs:
    if not re.fullmatch(r"[a-z0-9-]+", doc["id"]):
        raise ValueError("Document ID is not a safe filename")
    (args.destination / (doc["id"] + ".md")).write_text("# " + doc["title"] + "\n\n" + doc["text"] + "\n")
print(f"Exported {len(docs)} documents. Existing ingester uses paid embeddings when configured.")

