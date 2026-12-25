"""Evaluation metrics on tiny made-up data. These are not accuracy results."""
import json

from backend import evaluate
from backend.reconciler import reconcile
from backend.schemas import InvoiceExtraction, PackingListExtraction

INVOICE = {"doc_type": "invoice", "scanned": False, "expected_validation": "fail",
           "fields": {"invoice_number": "INV-1", "currency": "USD", "seller_name": None,
                      "subtotal": "100.00", "tax_amount": "0", "total_amount": "150"},
           "line_items": [{"description": "Product B", "quantity": "50",
                           "unit_price": "2", "line_total": "100"}]}
PACKING = {"doc_type": "packing_list", "scanned": True,
           "fields": {"invoice_reference": "INV-1"},
           "line_items": [{"description": "Product B", "quantity": "45"}]}
PAIR = {"invoice": "inv", "packing_list": "pl", "expected_status": "mismatch",
        "expected_issues": [{"type": "quantity_mismatch", "description": "Product B"}]}


class Response:
    def __init__(self, status_code, body):
        self.status_code, self.body = status_code, body

    def json(self):
        return self.body


class FakeClient:
    def __init__(self, fail_packing=False):
        self.fail_packing = fail_packing

    def post(self, url, files=None, json=None):
        invoice = {**INVOICE["fields"], "seller_name": "Invented Ltd",
                   "line_items": INVOICE["line_items"]}
        packing = {**PACKING["fields"], "line_items": PACKING["line_items"]}
        if url == "/api/reconcile":
            result = reconcile(InvoiceExtraction.model_validate(invoice),
                               PackingListExtraction.model_validate(packing))
            return Response(201, result.model_dump(mode="json"))
        if url.endswith("packing-list"):
            if self.fail_packing:
                return Response(502, {"detail": "Extraction failed"})
            return Response(201, {"document_id": "p", "extraction": {"data": packing}})
        return Response(201, {"document_id": "i", "extraction": {
            "data": invoice, "validation": {"status": "fail"}}})


def dataset(tmp_path):
    samples, truth = tmp_path / "docs", tmp_path / "truth"
    samples.mkdir()
    truth.mkdir()
    for name, content in (("inv", INVOICE), ("pl", PACKING)):
        (samples / f"{name}.pdf").write_bytes(b"%PDF-test")
        (truth / f"{name}.json").write_text(json.dumps(content))
    (truth / "pairs.json").write_text(json.dumps([PAIR]))
    return samples, truth


def test_metrics(tmp_path):
    report = evaluate.run(FakeClient(), *dataset(tmp_path))
    fields = report["field_extraction"]
    assert fields["fields_scored"] == 7 and fields["spurious"] == 1
    assert fields["accuracy"] == round(6 / 7, 4)
    assert fields["accuracy_on_present_values"] == 1
    assert report["line_items"]["row_f1"] == 1
    assert report["reconciliation"]["end_to_end"]["issue_recall"] == 1
    assert report["arithmetic_validation"]["ground_truth_input"]["anomaly_detection_rate"] == 1
    assert report["arithmetic_validation"]["end_to_end"]["false_alarm_rate"] is None
    assert report["failures"]["failure_rate"] == 0


def test_failures_count_against_end_to_end_only(tmp_path):
    samples, truth = dataset(tmp_path)
    (samples / "extra.pdf").write_bytes(b"%PDF-test")
    (truth / "broken.json").write_text("{")
    report = evaluate.run(FakeClient(fail_packing=True), samples, truth)
    assert report["failures"] == {"failed": 1, "total": 2, "failure_rate": 0.5}
    assert report["reconciliation"]["end_to_end"]["status_accuracy"] == 0
    assert report["reconciliation"]["ground_truth_input"]["status_accuracy"] == 1
    assert report["line_items"]["row_recall"] == 0.5
    assert report["pdfs_without_ground_truth"] == ["extra.pdf"]
    assert report["dataset_errors"][0].startswith("broken.json")


def test_wrong_rows_and_reports(tmp_path):
    path = tmp_path / "inv.json"
    path.write_text(json.dumps(INVOICE))
    predicted = InvoiceExtraction(line_items=[
        {"description": "product  b", "quantity": "55", "unit_price": "2.00",
         "line_total": "100"},
        {"description": "Invented", "quantity": "1"}])
    scores = evaluate.score_lines(evaluate.load_truth(path), predicted)
    assert (scores["correct_cells"], scores["cells"], scores["exact_rows"]) == (3, 4, 0)
    evaluate.save({"documents": [{"name": "=cmd", "wrong_fields": ["a", "b"]}]}, tmp_path)
    assert "'=cmd" in (tmp_path / "documents.csv").read_text(encoding="utf-8-sig")


def test_no_ground_truth_reports_nothing(tmp_path):
    assert evaluate.main(["--truth", str(tmp_path)]) == 1
