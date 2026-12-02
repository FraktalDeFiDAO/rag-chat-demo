"""Reproducible retrieval/answer comparisons with honest metric boundaries."""
from __future__ import annotations

import argparse
import html
import json
import math
import statistics
import sys
import time
from pathlib import Path

from .common import Problem, digest, json_http, text
from .retrieval import Engine, load_docs, tokens


def load_cases(path: Path, documents: list[dict]) -> list[dict]:
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    ids, known = set(), {d["id"] for d in documents}
    for case in cases:
        if not isinstance(case, dict) or not {"id", "question", "sources", "answer_terms", "abstain", "split"} <= case.keys():
            raise Problem(400, "Dataset case is missing fields")
        text(case["id"], "case ID", 100)
        text(case["question"], "question")
        if case["id"] in ids or case["split"] not in {"dev", "holdout"} or type(case["abstain"]) is not bool:
            raise Problem(400, "Invalid case ID, split or abstention label")
        if not isinstance(case["sources"], list) or any(not isinstance(s, str) or s not in known for s in case["sources"]):
            raise Problem(400, "Case references an unknown source")
        if not isinstance(case["answer_terms"], list) or any(not isinstance(s, str) or not s for s in case["answer_terms"]):
            raise Problem(400, "Invalid answer terms")
        if case["abstain"] and (case["sources"] or case["answer_terms"]):
            raise Problem(400, "Abstention cases cannot require answer terms or sources")
        ids.add(case["id"])
    if not cases:
        raise Problem(400, "Empty dataset")
    return cases


def normalize(response: object, rag_chat=False) -> dict:
    if not isinstance(response, dict) or not isinstance(response.get("answer"), str):
        raise Problem(502, "Candidate must return an answer string")
    citations = response.get("citations")
    # Adapter for the original TypeScript /chat response: sources are candidate
    # retrieval results, not automatically evidence that its answer uses them.
    original_chat = rag_chat and isinstance(citations, list) and all(isinstance(c, dict) and isinstance(c.get("source"), str) for c in citations)
    if original_chat:
        citations = [c["source"].removesuffix(".md") for c in citations]
    if not isinstance(citations, list) or any(not isinstance(c, str) for c in citations):
        raise Problem(502, "citations must be source IDs or /chat source objects")
    abstained = response.get("abstained")
    if abstained is None and original_chat:
        abstained = "does not contain" in response["answer"].lower() or "no documents" in response["answer"].lower()
    if type(abstained) is not bool:
        raise Problem(502, "Candidate must report abstained as a boolean")
    retrieved = response.get("retrieved_sources", citations)
    if not isinstance(retrieved, list) or any(not isinstance(s, str) for s in retrieved):
        raise Problem(502, "retrieved_sources must be a list of IDs")
    return {**response, "citations": citations, "retrieved_sources": retrieved, "abstained": abstained,
            "citation_semantics": "retrieved_context_only" if original_chat else "candidate_asserted_support"}


def score(case: dict, response: dict) -> dict:
    expected = set(case["sources"])
    retrieved = set(response["retrieved_sources"])
    cited = set(response["citations"])
    return {
        "retrieval_recall": len(expected & retrieved) / len(expected) if expected else None,
        "citation_id_precision": len(cited & expected) / len(cited) if cited else (0.0 if expected else None),
        "answer_term_recall_proxy": sum(term.lower() in response["answer"].lower() for term in case["answer_terms"]) / len(case["answer_terms"]) if case["answer_terms"] else None,
        "abstention_correct": float(response["abstained"] == case["abstain"]),
    }


def run(cases, docs, candidate, repetitions=1, http_url=None, manual=None, input_price=None, output_price=None, http_format="copper"):
    engine = Engine(docs, "openai" if candidate == "openai" else "extractive")
    results = []
    for repetition in range(repetitions):
        for case in cases:
            started = time.perf_counter()
            row = {"id": case["id"], "repetition": repetition, "split": case["split"], "error": None}
            try:
                if candidate == "http":
                    response = json_http(http_url, {"question": case["question"]})
                else:
                    response = engine.answer(case["question"])
                response = normalize(response, rag_chat=http_format == "rag-chat" and candidate == "http")
                row.update({"response": response, "schema_valid": True, "metrics": score(case, response)})
            except (Problem, ValueError, TypeError) as exc:
                row.update({"error": str(exc), "schema_valid": False, "metrics": {
                    "retrieval_recall": 0.0 if case["sources"] else None,
                    "citation_id_precision": 0.0 if case["sources"] else None,
                    "answer_term_recall_proxy": 0.0 if case["answer_terms"] else None,
                    "abstention_correct": 0.0}})
            row["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
            verdict = (manual or {}).get(f"{case['id']}:{repetition}", {})
            if isinstance(verdict, dict) and type(verdict.get("grounded")) is bool and row.get("response") and verdict.get("response_sha256") == digest(row["response"]):
                row["manual_grounded"] = verdict["grounded"]
            results.append(row)
    summary = {"cases": len(cases), "requests": len(results), "errors": sum(r["error"] is not None for r in results),
               "schema_valid_rate": sum(r["schema_valid"] for r in results) / len(results)}
    for metric in ("retrieval_recall", "citation_id_precision", "answer_term_recall_proxy", "abstention_correct"):
        values = [r["metrics"][metric] for r in results if r["metrics"][metric] is not None]
        summary[metric] = statistics.mean(values) if values else None
        summary[metric + "_n"] = len(values)
    latencies = sorted(r["latency_ms"] for r in results)
    summary["latency_median_ms"] = statistics.median(latencies)
    summary["latency_p95_ms"] = latencies[max(0, math.ceil(len(latencies) * .95) - 1)]
    judged = [r for r in results if "manual_grounded" in r and r["error"] is None]
    summary["manually_reviewed_requests"] = len(judged)
    summary["unsupported_answer_rate_manual"] = sum(not r["manual_grounded"] for r in judged) / len(judged) if judged else None
    usages = [r.get("response", {}).get("usage") for r in results]
    measured = [u for u in usages if isinstance(u, dict) and all(type(u.get(k)) is int and u[k] >= 0 for k in ("input_tokens", "output_tokens"))]
    summary["usage_observed_requests"] = len(measured)
    summary["input_tokens_observed"] = sum(u["input_tokens"] for u in measured) if measured else None
    summary["output_tokens_observed"] = sum(u["output_tokens"] for u in measured) if measured else None
    summary["observed_usage_cost_usd"] = (sum(u["input_tokens"] for u in measured) * input_price + sum(u["output_tokens"] for u in measured) * output_price) / 1_000_000 if measured and input_price is not None and output_price is not None else None
    return {"candidate": candidate, "candidate_model": engine.model if candidate == "openai" else ("lexical-extractive-v1" if candidate == "extractive" else "HTTP endpoint"),
            "dataset_sha256": digest(cases), "documents_sha256": digest(docs), "repetitions": repetitions,
            "pricing_usd_per_million": {"input": input_price, "output": output_price}, "summary": summary, "results": results,
            "limitations": ["Citation IDs and answer terms are proxies, not proof of semantic grounding.", "Unsupported-answer rate requires manual verdicts; unreviewed is null.", "Usage is provider-reported. Missing usage and failed attempts are not counted as zero cost.", "Fixture results do not establish production accuracy."]}


def write_report(report, output: Path):
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    rows = "".join(f"<tr><th>{html.escape(k)}</th><td>{html.escape(str(v))}</td></tr>" for k, v in report["summary"].items())
    failures = "".join(f"<li>{html.escape(r['id'])}: {html.escape(r['error'] or json.dumps(r['metrics']))}</li>" for r in report["results"] if r["error"] or r["metrics"]["abstention_correct"] == 0)
    (output / "report.html").write_text(f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>CopperEval report</title><style>body{{font:17px/1.6 system-ui;max-width:960px;margin:40px auto;padding:0 20px;color:#183144}}table{{border-collapse:collapse;width:100%}}th,td{{padding:9px;border:1px solid #c9d6df;text-align:left}}th{{background:#edf3f6}}code{{overflow-wrap:anywhere}}</style><h1>CopperEval report</h1><p>Candidate: {html.escape(report['candidate'])}. Requests: {report['summary']['requests']}.</p><p>Dataset SHA256: <code>{report['dataset_sha256']}</code></p><table>{rows}</table><h2>Failures and abstention mismatches</h2><ul>{failures or '<li>None in this run.</li>'}</ul><h2>Measurement limits</h2><ul>{''.join('<li>'+html.escape(x)+'</li>' for x in report['limitations'])}</ul></html>''')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "compare":
        return compare(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docs", type=Path, default=Path(__file__).resolve().parent / "data/documents.json")
    parser.add_argument("--dataset", type=Path, default=Path(__file__).resolve().parent / "data/questions.jsonl")
    parser.add_argument("--split", choices=["dev", "holdout", "all"], default="dev")
    parser.add_argument("--candidate", choices=["extractive", "openai", "http"], default="extractive")
    parser.add_argument("--http-url")
    parser.add_argument("--http-format", choices=["copper", "rag-chat"], default="copper")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--manual-verdicts", type=Path)
    parser.add_argument("--input-price", type=float, help="USD per million observed input tokens")
    parser.add_argument("--output-price", type=float, help="USD per million observed output tokens")
    parser.add_argument("--max-error-rate", type=float, default=0)
    parser.add_argument("--min-abstention-accuracy", type=float, default=0)
    parser.add_argument("--output", type=Path, default=Path("copper-data/eval"))
    args = parser.parse_args(argv)
    if not 1 <= args.repeat <= 10 or not 0 <= args.max_error_rate <= 1 or not 0 <= args.min_abstention_accuracy <= 1:
        parser.error("Invalid repetition count or threshold")
    if any(x is not None and (not math.isfinite(x) or x < 0) for x in (args.input_price, args.output_price)):
        parser.error("Prices must be finite and nonnegative")
    if args.candidate == "http" and not args.http_url:
        parser.error("--candidate http needs --http-url")
    try:
        docs = load_docs(args.docs)
        cases = [c for c in load_cases(args.dataset, docs) if args.split == "all" or c["split"] == args.split]
        if not cases:
            raise Problem(400, "No cases in selected split")
        manual = json.loads(args.manual_verdicts.read_text()) if args.manual_verdicts else None
        if manual is not None and not isinstance(manual, dict):
            raise Problem(400, "Manual verdicts must map case IDs to grounded boolean verdicts")
        report = run(cases, docs, args.candidate, args.repeat, args.http_url, manual, args.input_price, args.output_price, args.http_format)
        report["split"] = args.split
        write_report(report, args.output)
        print(json.dumps(report["summary"], indent=2))
        return int(report["summary"]["errors"] / report["summary"]["requests"] > args.max_error_rate or report["summary"]["abstention_correct"] < args.min_abstention_accuracy)
    except (Problem, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


def compare(argv):
    parser = argparse.ArgumentParser(description="Compare reports only when dataset, corpus, split and repetition count match")
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, default=Path("copper-data/comparison"))
    args = parser.parse_args(argv)
    try:
        reports = [json.loads(p.read_text()) for p in args.reports]
        if len(reports) < 2:
            raise ValueError("Need at least two reports")
        signature = lambda r: (r["dataset_sha256"], r["documents_sha256"], r["split"], r["repetitions"])
        if any(signature(r) != signature(reports[0]) for r in reports):
            raise ValueError("Reports have different datasets, corpora, splits or repetition counts")
        rows = [{"candidate": r["candidate"], "model": r["candidate_model"], **r["summary"]} for r in reports]
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "comparison.json").write_text(json.dumps(rows, indent=2) + "\n")
        cols = ["candidate", "model", "errors", "retrieval_recall", "citation_id_precision", "abstention_correct", "latency_p95_ms", "observed_usage_cost_usd"]
        table = "<tr>" + "".join("<th>" + html.escape(c) + "</th>" for c in cols) + "</tr>"
        table += "".join("<tr>" + "".join("<td>" + html.escape(str(row[c])) + "</td>" for c in cols) + "</tr>" for row in rows)
        (args.output / "comparison.html").write_text('<!doctype html><html lang="en"><meta charset="utf-8"><title>CopperEval comparison</title><style>body{font:16px system-ui;margin:30px}td,th{padding:12px;border:1px solid #ccc}table{border-collapse:collapse}</style><h1>CopperEval comparison</h1><p>Same corpus and evaluation cases. Missing usage is unknown, not free. Proxy metrics do not establish semantic accuracy.</p><table>' + table + '</table></html>')
        print(f"Compared {len(rows)} reports in {args.output}")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

