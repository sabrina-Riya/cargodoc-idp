"""Measure the pipeline against manually verified ground truth.

    python -m backend.evaluate

Documents go through the real API endpoints (in process, with a temporary
database), so the evaluated code is the code the dashboard uses. Every number
comes from that run. A metric with nothing to measure is null, never 0 or 100.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from backend.reconciler import reconcile
from backend.schemas import InvoiceExtraction, PackingListExtraction
from backend.validator import validate_invoice

SCHEMAS = {"invoice": InvoiceExtraction, "packing_list": PackingListExtraction}
ENDPOINTS = {"invoice": "/api/extract/invoice", "packing_list": "/api/extract/packing-list"}
PAIRS_FILE = "pairs.json"


def ratio(numerator: int, denominator: int):
    return round(numerator / denominator, 4) if denominator else None


def same(expected, actual) -> bool:
    """Numbers and dates compare by value; text ignores case and extra spaces."""
    if isinstance(expected, str) and isinstance(actual, str):
        return " ".join(expected.casefold().split()) == " ".join(actual.casefold().split())
    return expected == actual


# ---------- Ground truth ----------
def load_truth(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    doc_type = raw["doc_type"]
    fields, lines = raw.get("fields", {}), raw.get("line_items", [])
    model = SCHEMAS[doc_type].model_validate({**fields, "line_items": lines})
    expected_validation = raw.get("expected_validation")
    if expected_validation not in (None, "pass", "fail", "uncertain"):
        raise ValueError("expected_validation must be pass, fail or uncertain")
    return {"name": path.stem, "doc_type": doc_type, "file": raw.get("file", f"{path.stem}.pdf"),
            "scanned": raw.get("scanned"), "model": model, "field_names": list(fields),
            "line_names": [list(line) for line in lines],
            "expected_validation": expected_validation}


# ---------- Extraction metrics ----------
def score_fields(truth: dict, predicted) -> dict:
    """Score only the header fields the ground truth lists. No prediction = all wrong."""
    result = {"total": 0, "correct": 0, "value_total": 0, "value_correct": 0,
              "missing": [], "wrong": [], "spurious": []}
    for name in truth["field_names"]:
        expected = getattr(truth["model"], name)
        actual = getattr(predicted, name) if predicted else None
        correct = predicted is not None and same(expected, actual)
        result["total"] += 1
        result["correct"] += correct
        if expected is not None:
            result["value_total"] += 1
            result["value_correct"] += correct
        if predicted and not correct:
            kind = "missing" if actual is None else "spurious" if expected is None else "wrong"
            result[kind].append(name)
    return result


def score_lines(truth: dict, predicted) -> dict:
    """Pair each expected row with at most one predicted row, then compare cells."""
    expected_rows = truth["model"].line_items
    actual_rows = predicted.line_items if predicted else []

    def equal(i, j, name):
        return same(getattr(expected_rows[i], name), getattr(actual_rows[j], name))

    candidates = []
    for i, names in enumerate(truth["line_names"]):
        for j in range(len(actual_rows)):
            identified = any(n in names and getattr(expected_rows[i], n) is not None
                             and equal(i, j, n) for n in ("description", "product_code"))
            if identified:
                candidates.append((-sum(equal(i, j, n) for n in names), i, j))
    pairs, used = {}, set()
    for _, i, j in sorted(candidates):
        if i not in pairs and j not in used:
            pairs[i] = j
            used.add(j)

    result = Counter(expected_rows=len(expected_rows), predicted_rows=len(actual_rows))
    for i, names in enumerate(truth["line_names"]):
        result["cells"] += len(names)
        product_row = {"description", "quantity"} <= set(names)
        result["product_quantity_rows"] += product_row
        if i not in pairs:
            continue
        j = pairs[i]
        correct = sum(equal(i, j, n) for n in names)
        result["correct_cells"] += correct
        result["exact_rows"] += correct == len(names)
        result["product_quantity_correct"] += (
            product_row and equal(i, j, "description") and equal(i, j, "quantity"))
    return dict(result)


# ---------- Reconciliation and arithmetic ----------
def issue_keys(result: dict) -> Counter:
    """(issue type, product) pairs. low_confidence is about extraction, not the goods."""
    def key(kind, description):
        return kind, " ".join((description or "").casefold().split())

    keys = Counter(key(issue["type"], line.get("description"))
                   for line in result["lines"] for issue in line["issues"]
                   if issue["type"] != "low_confidence")
    keys.update(key(issue["type"], None) for issue in result["reference_issues"])
    return keys


def score_reconciliation(cases: list[tuple[dict, dict | None]]) -> dict:
    """cases: (expected pair, reconciliation result or None if it could not run)."""
    status_ok = found = predicted_total = expected_total = 0
    for expected, result in cases:
        wanted = Counter(
            (i["type"], " ".join((i.get("description") or "").casefold().split()))
            for i in expected.get("expected_issues", []))
        expected_total += sum(wanted.values())
        if result is None:
            continue
        got = issue_keys(result)
        status_ok += result["status"] == expected["expected_status"]
        found += sum((wanted & got).values())
        predicted_total += sum(got.values())
    return {"pairs": len(cases), "status_accuracy": ratio(status_ok, len(cases)),
            "issue_precision": ratio(found, predicted_total),
            "issue_recall": ratio(found, expected_total),
            "expected_issues": expected_total, "reported_issues": predicted_total}


def score_arithmetic(cases: list[tuple[str, str | None]]) -> dict:
    """cases: (expected validation status, actual status or None on failure)."""
    anomalies = [actual for expected, actual in cases if expected == "fail"]
    clean = [actual for expected, actual in cases if expected == "pass"]
    return {"invoices": len(cases),
            "status_accuracy": ratio(sum(e == a for e, a in cases), len(cases)),
            "anomalies": len(anomalies),
            "anomaly_detection_rate": ratio(anomalies.count("fail"), len(anomalies)),
            "clean_invoices": len(clean),
            "false_alarm_rate": ratio(clean.count("fail"), len(clean))}


def latency(seconds: list[float]) -> dict:
    if not seconds:
        return {"documents": 0, "mean": None, "median": None, "p95": None, "max": None}
    ordered = sorted(seconds)
    return {"documents": len(ordered), "mean": round(statistics.fmean(ordered), 3),
            "median": round(statistics.median(ordered), 3),
            "p95": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 3),
            "max": round(ordered[-1], 3)}


# ---------- Run ----------
def run(client, samples: Path, truth_dir: Path, delay: float = 0.0) -> dict:
    """client: anything with requests-style .post (a FastAPI TestClient)."""
    truths, errors = {}, []
    for path in sorted(truth_dir.glob("*.json")):
        if path.name == PAIRS_FILE:
            continue
        try:
            truth = load_truth(path)
            if not (samples / truth["file"]).is_file():
                raise FileNotFoundError(f"missing PDF: {truth['file']}")
            truths[truth["name"]] = truth
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"{path.name}: {type(exc).__name__}: {exc}")

    documents, responses, predictions = [], {}, {}
    for number, (name, truth) in enumerate(truths.items()):
        if number and delay:
            time.sleep(delay)
        row = {"name": name, "doc_type": truth["doc_type"], "scanned": truth["scanned"],
               "ok": False, "status_code": None, "error": "", "seconds": None}
        started = time.perf_counter()
        try:
            with (samples / truth["file"]).open("rb") as pdf:
                response = client.post(ENDPOINTS[truth["doc_type"]],
                                       files={"file": (truth["file"], pdf, "application/pdf")})
            row["status_code"] = response.status_code
            if response.status_code != 201:
                row["error"] = str(response.json().get("detail", ""))[:200]
            else:
                body = response.json()
                predictions[name] = SCHEMAS[truth["doc_type"]].model_validate(
                    body["extraction"]["data"])
                responses[name] = body
                row["ok"] = True
        except Exception as exc:  # any crash is a failed document, not a failed run
            row["error"] = f"{type(exc).__name__}: {exc}"[:200]
        row["seconds"] = round(time.perf_counter() - started, 3)
        print(f"{name}: {'ok' if row['ok'] else 'FAILED'} ({row['seconds']} s)", file=sys.stderr)
        documents.append(row)

    totals, lines = Counter(), Counter()
    for row in documents:
        truth, predicted = truths[row["name"]], predictions.get(row["name"])
        scores = score_fields(truth, predicted)
        for key in ("total", "correct", "value_total", "value_correct"):
            totals[key] += scores[key]
        for key in ("missing", "wrong", "spurious"):
            totals[key] += len(scores[key])
            row[f"{key}_fields"] = scores[key]
        row["fields_correct"], row["fields_total"] = scores["correct"], scores["total"]
        lines.update(score_lines(truth, predicted))

    pairs, pair_file = [], truth_dir / PAIRS_FILE
    if pair_file.is_file():
        try:
            pairs = json.loads(pair_file.read_text(encoding="utf-8-sig"))
            if not isinstance(pairs, list):
                raise ValueError("expected a list")
        except ValueError as exc:
            errors.append(f"{PAIRS_FILE}: {exc}")
            pairs = []
    isolated, end_to_end = [], []
    for pair in pairs:
        try:
            names = pair["invoice"], pair["packing_list"]
            invoice, packing = (truths[n] for n in names)
            if (invoice["doc_type"], packing["doc_type"]) != ("invoice", "packing_list"):
                raise ValueError("wrong document types")
            pair["expected_status"]
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"{PAIRS_FILE}: bad entry {pair}: {type(exc).__name__}: {exc}")
            continue
        isolated.append((pair, reconcile(invoice["model"],
                                         packing["model"]).model_dump(mode="json")))
        result = None
        if all(n in responses for n in names):
            try:
                response = client.post("/api/reconcile", json={
                    "invoice_id": responses[names[0]]["document_id"],
                    "packing_list_id": responses[names[1]]["document_id"]})
                if response.status_code == 201:
                    result = response.json()
                else:
                    errors.append(f"reconcile {names}: HTTP {response.status_code}")
            except Exception as exc:
                errors.append(f"reconcile {names}: {type(exc).__name__}: {exc}"[:200])
        end_to_end.append((pair, result))

    checked = [t for t in truths.values()
               if t["doc_type"] == "invoice" and t["expected_validation"]]
    arithmetic_isolated = [(t["expected_validation"],
                            validate_invoice(t["model"]).status.value) for t in checked]
    arithmetic_end = [(t["expected_validation"], responses.get(t["name"], {})
                       .get("extraction", {}).get("validation", {}).get("status"))
                      for t in checked]

    used = {t["file"] for t in truths.values()}
    failed = sum(not d["ok"] for d in documents)
    timed = [d for d in documents if d["ok"]]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dataset": {"documents": len(documents), "pairs": len(isolated),
                    "scanned": sum(d["scanned"] is True for d in documents),
                    "digital": sum(d["scanned"] is False for d in documents)},
        "dataset_errors": errors,
        "pdfs_without_ground_truth": sorted(
            p.name for p in samples.glob("*.pdf") if p.name not in used),
        "failures": {"failed": failed, "total": len(documents),
                     "failure_rate": ratio(failed, len(documents))},
        "latency_seconds": {
            "all_successful": latency([d["seconds"] for d in timed]),
            "digital": latency([d["seconds"] for d in timed if d["scanned"] is False]),
            "scanned": latency([d["seconds"] for d in timed if d["scanned"] is True])},
        "field_extraction": {
            "accuracy": ratio(totals["correct"], totals["total"]),
            "accuracy_on_present_values": ratio(totals["value_correct"], totals["value_total"]),
            "fields_scored": totals["total"], "missing": totals["missing"],
            "wrong": totals["wrong"], "spurious": totals["spurious"]},
        "line_items": {
            "row_precision": ratio(lines["exact_rows"], lines["predicted_rows"]),
            "row_recall": ratio(lines["exact_rows"], lines["expected_rows"]),
            "row_f1": ratio(2 * lines["exact_rows"],
                            lines["expected_rows"] + lines["predicted_rows"]),
            "cell_accuracy": ratio(lines["correct_cells"], lines["cells"]),
            "product_and_quantity_accuracy": ratio(lines["product_quantity_correct"],
                                                   lines["product_quantity_rows"]),
            "expected_rows": lines["expected_rows"],
            "predicted_rows": lines["predicted_rows"]},
        "reconciliation": {"ground_truth_input": score_reconciliation(isolated),
                           "end_to_end": score_reconciliation(end_to_end)},
        "arithmetic_validation": {"ground_truth_input": score_arithmetic(arithmetic_isolated),
                                  "end_to_end": score_arithmetic(arithmetic_end)},
        "documents": documents,
    }


def save(report: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    columns = ["name", "doc_type", "scanned", "ok", "status_code", "seconds", "fields_correct",
               "fields_total", "missing_fields", "wrong_fields", "spurious_fields", "error"]
    with (out / "documents.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in report["documents"]:
            cells = {k: "; ".join(v) if isinstance(v, list) else v for k, v in row.items()}
            # stop spreadsheet apps from running text as a formula
            writer.writerow({k: f"'{v}" if isinstance(v, str) and v.startswith(
                ("=", "+", "-", "@")) else v for k, v in cells.items()})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", type=Path, default=Path("sample_docs"))
    parser.add_argument("--truth", type=Path, default=Path("evaluation/ground_truth"))
    parser.add_argument("--out", type=Path, default=Path("evaluation/results"))
    parser.add_argument("--delay", type=float, default=0.0,
                        help="seconds between documents, for API rate limits")
    args = parser.parse_args(argv)
    if not any(p.name != PAIRS_FILE for p in args.truth.glob("*.json")):
        print(f"No ground-truth files in {args.truth}. See README.md.", file=sys.stderr)
        return 1

    from dotenv import load_dotenv
    load_dotenv()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        # never mix evaluation uploads into the real history
        os.environ["CARGODOC_DB"] = str(Path(folder) / "eval.db")
        os.environ["CARGODOC_REVIEW_DB"] = str(Path(folder) / "eval_reviews.db")
        from fastapi.testclient import TestClient

        from backend.extractor import ConfigError, create_client
        from backend.main import app, get_db
        try:
            create_client()
        except ConfigError as exc:
            print(f"Configuration error: {exc}", file=sys.stderr)
            return 1
        get_db.cache_clear()
        report = run(TestClient(app, raise_server_exceptions=False),
                     args.samples, args.truth, args.delay)
    save(report, args.out)
    print(json.dumps({k: v for k, v in report.items() if k != "documents"}, indent=2))
    print(f"Saved {args.out / 'report.json'} and {args.out / 'documents.csv'}", file=sys.stderr)
    return 0 if report["documents"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
