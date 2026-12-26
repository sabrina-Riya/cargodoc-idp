"""CargoDoc AI review dashboard.

Presentation only: extraction, validation, matching and persistence all happen
in the FastAPI backend, and this file talks to it over HTTP.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os

import pandas as pd
import requests
import streamlit as st

API = os.getenv("CARGODOC_API_URL", "http://127.0.0.1:8000").rstrip("/")
LABELS = {"invoice": "Invoice", "packing_list": "Packing list"}
ENDPOINTS = {"invoice": "/api/extract/invoice", "packing_list": "/api/extract/packing-list"}
AMBER, RED, GREEN = ("background-color: #ffe8a3; color: #111",
                     "background-color: #ffc7c2; color: #111",
                     "background-color: #cdeccd; color: #111")
ISSUE_FIELD = {"quantity_mismatch": "quantity", "quantity_missing": "quantity",
               "unit_mismatch": "unit", "unit_unverified": "unit",
               "product_code_mismatch": "product_code", "ambiguous_match": "description",
               "missing_product": "description", "unexpected_product": "description",
               "unidentified_product": "description", "description_conflict": "description"}
REFERENCE_FIELD = {"invoice": "invoice_number", "packing_list": "invoice_reference"}
DISCREPANCY = ("mismatch", "missing", "unexpected")  # LineResult statuses


# ---------- API ----------
class ApiError(Exception):
    pass


def api(method: str, path: str, timeout: int = 30, **kwargs):
    try:
        response = requests.request(method, API + path, timeout=timeout, **kwargs)
    except requests.ConnectionError as exc:
        raise ApiError(f"Cannot reach the backend at {API}. Start it with: "
                       "uvicorn backend.main:app --reload") from exc
    except requests.Timeout as exc:
        raise ApiError("The backend took too long to answer. It may still be working, "
                       "so check History before trying again.") from exc
    except requests.RequestException as exc:
        raise ApiError(f"Request failed: {exc}") from exc
    if not response.ok:
        try:
            detail = response.json()["detail"]
        except (ValueError, KeyError, TypeError):
            detail = response.text[:300] or response.reason
        raise ApiError(f"{response.status_code}: {detail}")
    try:
        return response.json()
    except ValueError as exc:
        raise ApiError("The backend returned an unreadable response.") from exc


def review_of(doc_type: str) -> dict | None:
    """Current saved version of the open document of this type."""
    document = st.session_state.docs.get(doc_type)
    return api("GET", f"/api/documents/{document['id']}/review") if document else None


# ---------- Display helpers ----------
def text(value) -> str:
    if value is None:
        return ""
    return json.dumps(value) if isinstance(value, (dict, list)) else str(value)


def current_reconciliation(reviews: dict) -> tuple[dict | None, bool]:
    """Return (result for the open pair, True if documents changed since it ran)."""
    saved = st.session_state.recon
    ids = tuple(st.session_state.docs.get(t, {}).get("id") for t in LABELS)
    if not saved or saved["ids"] != ids:
        return None, False
    revisions = saved["result"].get("document_revisions", {})
    stale = any(r and revisions.get(t, 0) != r["revision"] for t, r in reviews.items())
    return saved["result"], stale


def mismatch_cells(doc_type: str, result: dict | None) -> set[tuple[int, str]]:
    side = "invoice" if doc_type == "invoice" else "packing"
    cells = set()
    for line in (result or {}).get("lines", []):
        for issue in line["issues"]:
            field = ISSUE_FIELD.get(issue["type"])  # low_confidence is already amber
            if field:  # row numbers from the reconciler are 1-based
                cells.update((n - 1, field) for n in line[f"{side}_lines"])
    return cells


def show_extraction(review: dict, mismatches: set, reference_issue: bool) -> None:
    data, uncertain = review["data"], review["uncertain"]
    header = pd.DataFrame([{"Field": f, "Value": text(data.get(f))}
                           for f in review["header_fields"]])
    def colour_header(row):
        if reference_issue and row["Field"] == REFERENCE_FIELD[review["doc_type"]]:
            return [RED] * len(row)
        return [AMBER if row["Field"] in uncertain["header"] else ""] * len(row)

    st.dataframe(header.style.apply(colour_header, axis=1), hide_index=True, width="stretch")

    st.markdown("**Line items**")
    fields = review["line_fields"]
    rows = [{f: text(line.get(f)) for f in fields} for line in data.get("line_items", [])]
    if not rows:
        st.info("No line items were extracted.")
        return
    table = pd.DataFrame(rows, columns=fields)

    def colour(frame):
        styles = pd.DataFrame("", index=frame.index, columns=frame.columns)
        for i, names in enumerate(uncertain["lines"]):
            for name in names:
                if name in styles.columns:
                    styles.loc[i, name] = AMBER
        for i, name in mismatches:
            if i in styles.index and name in styles.columns:
                styles.loc[i, name] = RED
        return styles

    table.index = range(len(table))
    st.dataframe(table.style.apply(colour, axis=None), width="stretch")
    st.caption("Amber: low extraction confidence. Red: reconciliation issue.")


def show_validation(report: dict | None) -> None:
    if not report:
        return
    st.markdown("**Financial validation**")
    message = f"Validation status: {report['status']}"
    if report["status"] == "pass":
        st.success(message)
    else:
        st.warning(message)
    for check in report["checks"]:
        if check["status"] != "pass":
            st.warning(f"{check['name'].replace('_', ' ')}: {check['message']}")
    if report["checks"]:
        table = pd.DataFrame([{k: text(v) for k, v in c.items()} for c in report["checks"]])
        colours = {"fail": RED, "uncertain": AMBER}
        st.dataframe(table.style.apply(
            lambda row: [colours.get(row["status"], "")] * len(row), axis=1),
            hide_index=True, width="stretch")


def preview(doc_type: str, key: str) -> None:
    document = st.session_state.docs.get(doc_type)
    if not document:
        return
    if document.get("pdf"):
        st.pdf(document["pdf"], height=750, key=key)
        return
    st.info("The backend does not keep original PDFs. Attach the same file to preview it.")
    upload = st.file_uploader("Original PDF", type="pdf", key=f"attach-{key}-{document['id']}")
    if upload:
        digest = hashlib.sha256(upload.getvalue()).hexdigest()
        if digest == api("GET", f"/api/documents/{document['id']}")["sha256"]:
            document["pdf"] = upload.getvalue()
            st.rerun()
        st.error("This is not the file that was originally processed.")


# ---------- Pages ----------
def page_upload() -> None:
    st.header("Upload and extract")
    st.caption("PDF only, up to 10 MB. Document text is sent to Google for extraction.")
    for column, doc_type in zip(st.columns(2), LABELS):
        with column.container(border=True):

            st.subheader(LABELS[doc_type])
            upload = st.file_uploader(f"{LABELS[doc_type]} PDF", type="pdf",
                                      key=f"upload-{doc_type}")
            if st.button(f"Extract {LABELS[doc_type].lower()}", type="primary",
                         disabled=upload is None, key=f"extract-{doc_type}"):
                try:
                    with st.spinner("Extracting. Scanned pages can take a few minutes."):
                        result = api("POST", ENDPOINTS[doc_type], timeout=600,
                                     files={"file": (upload.name, upload.getvalue(),
                                                     "application/pdf")})
                    st.session_state.docs[doc_type] = {
                        "id": result["document_id"], "name": upload.name,
                        "pdf": upload.getvalue()}
                    st.session_state.recon = None
                    st.success("Extracted. Open 'Review and correct' to check the values.")
                except ApiError as exc:
                    st.error(str(exc))
            opened = st.session_state.docs.get(doc_type)
            if upload and (not opened or opened.get("pdf") != upload.getvalue()):
                st.caption("Selected file, not yet extracted")
                st.pdf(upload.getvalue(), height=600, key=f"pending-{doc_type}")
            elif opened:
                st.caption(f"Open document: {opened.get('name') or opened['id']}")
                preview(doc_type, f"up-{doc_type}")


def page_review() -> None:
    st.header("Review and correct")
    available = [t for t in LABELS if t in st.session_state.docs]
    if not available:
        st.info("Upload a document, or open one from History.")
        return
    doc_type = st.radio("Document", available, format_func=LABELS.get, horizontal=True)
    reviews = {t: review_of(t) for t in LABELS}
    review = reviews[doc_type]
    result, stale = current_reconciliation(reviews)
    mismatches = set() if stale else mismatch_cells(doc_type, result)
    left, right = st.columns([1, 1], gap="large")
    with left:
        preview(doc_type, f"rv-{doc_type}")
    with right:
        status = review["review_status"]
        st.badge(
            status.replace("_", " ").title(),
            color={"approved": "green", "needs_review": "orange"}.get(status, "gray"),
        )

        b, c = st.columns(2)
        b.metric("Revision", review["revision"])
        seconds = review["processing_seconds"]
        c.metric("Processing time", "Not recorded" if seconds is None else f"{seconds:.1f} s")
        for warning in review["warnings"]:
            st.warning(f"Extraction: {text(warning)}")
        view, edit = st.tabs(["Extracted values", "Correct and approve"])
        with view:
            references = [] if stale or not result else result["reference_issues"]
            show_extraction(review, mismatches, bool(references))
            show_validation(review["validation"])
        with edit:
            correction_form(review)


def correction_form(review: dict) -> None:
    data, document_id = review["data"], review["document_id"]
    key = f"{document_id}-{review['revision']}"
    fields = review["line_fields"]
    with st.form(f"form-{key}"):
        header = st.data_editor(
            pd.DataFrame([{"Field": f, "Value": text(data.get(f))}
                          for f in review["header_fields"]]),
            disabled=["Field"], hide_index=True, width="stretch", key=f"head-{key}")
        st.markdown("**Line items** (you can add or delete rows)")
        rows = [{"_row": i, **{f: text(line.get(f)) for f in fields}}
                for i, line in enumerate(data.get("line_items", []))]
        lines = st.data_editor(
            pd.DataFrame(rows, columns=["_row", *fields], dtype=object),
            column_config={"_row": None,
                           **{f: st.column_config.TextColumn(f) for f in fields}},
            num_rows="dynamic", hide_index=True, width="stretch", key=f"lines-{key}")
        st.caption("Write numbers without currency symbols or separators (1234.50). "
                   "Dates are YYYY-MM-DD. Leave unknown values empty.")
        reviewer = st.text_input("Reviewer name")
        note = st.text_area("Review note")
        first, second = st.columns(2)
        reviewed = first.form_submit_button("Save as reviewed", width="stretch")
        approved = second.form_submit_button("Save and approve", type="primary",
                                             width="stretch")
    if not (reviewed or approved):
        return

    def clean(value):
        return None if pd.isna(value) or not str(value).strip() else str(value).strip()

    items, sources = [], []
    for _, row in lines.iterrows():
        item = {f: clean(row[f]) for f in fields}
        source = None if pd.isna(row["_row"]) else int(row["_row"])
        if source is None and not any(item.values()):
            continue  # an empty row added by accident
        items.append(item)
        sources.append(source)
    payload = {row["Field"]: clean(row["Value"]) for _, row in header.iterrows()}
    payload["line_items"] = items
    try:
        api("PUT", f"/api/documents/{document_id}/review", json={
            "data": payload, "source_rows": sources,
            "status": "approved" if approved else "reviewed",
            "base_revision": review["revision"], "reviewer": reviewer, "note": note})
    except ApiError as exc:
        st.error(str(exc))
        return
    st.session_state.flash = "Saved. Run reconciliation again to use the new values."
    st.rerun()


def result_rows(result: dict) -> list[dict]:
    rows = []
    for line in result["lines"]:
        rows.append({
            "status": line["status"],
            "description": text(line["description"]),
            "invoice quantity": text(line["invoice_quantity"]),
            "packing quantity": text(line["packing_quantity"]),
            "issues": "; ".join(f"{i['type'].replace('_', ' ')}: {i['message']}"
                                for i in line["issues"]),
            "invoice lines": ", ".join(map(str, line["invoice_lines"])),
            "packing lines": ", ".join(map(str, line["packing_lines"])),
            "types": [i["type"] for i in line["issues"]]})
    return rows


def page_reconciliation() -> None:
    st.header("Reconciliation")
    docs = st.session_state.docs
    if not all(t in docs for t in LABELS):
        st.info("Open both an invoice and a packing list first.")
        return
    reviews = {t: review_of(t) for t in LABELS}
    for column, doc_type in zip(st.columns(2), LABELS):
        column.markdown(f"**{LABELS[doc_type]}:** {docs[doc_type].get('name') or docs[doc_type]['id']}")
        column.caption(f"Revision {reviews[doc_type]['revision']}, "
                       f"{reviews[doc_type]['review_status'].replace('_', ' ')}")
    if st.button("Run reconciliation", type="primary"):
        ids = tuple(docs[t]["id"] for t in LABELS)
        result = api("POST", "/api/reconcile", timeout=120,
                     json={"invoice_id": ids[0], "packing_list_id": ids[1]})
        st.session_state.recon = {"ids": ids, "result": result}
    result, stale = current_reconciliation(reviews)
    if not result:
        return
    if stale:
        st.warning("A document was corrected after this run. Run reconciliation again.")

    rows = result_rows(result)
    status = result["status"]
    a, b, c, d = st.columns(4)
    a.metric("Matched items", sum(r["status"] == "matched" for r in rows), border=True)
    b.metric("Mismatched items", sum(r["status"] in DISCREPANCY for r in rows),
             help="Includes missing and unexpected products", border=True)
    c.metric("Needs review", sum(r["status"] == "needs_review" for r in rows), border=True)
    d.metric("Human review required", "No" if status == "matched" else "Yes", border=True)
    if status == "matched":
        st.success("All items match.")
    elif status == "mismatch":
        st.error("Discrepancies found.")
    else:
        st.warning("A person needs to check this result.")
    for issue in result["reference_issues"]:
        show = st.error if issue["type"] == "reference_mismatch" else st.warning
        show(issue["message"])
    for warning in result["warnings"]:
        st.warning(warning)
    show_validation(reviews["invoice"]["validation"])

    groups = {"All": lambda r: True,
              "Matched": lambda r: r["status"] == "matched",
              "Quantity discrepancies":
                  lambda r: {"quantity_mismatch", "quantity_missing"} & set(r["types"]),
              "Missing products": lambda r: "missing_product" in r["types"],
              "Unexpected products": lambda r: "unexpected_product" in r["types"],
              "Needs review": lambda r: r["status"] == "needs_review"}
    for tab, (name, keep) in zip(st.tabs(list(groups)), groups.items()):
        with tab:
            selected = [{k: v for k, v in r.items() if k != "types"} for r in rows if keep(r)]
            if not selected:
                st.caption("None.")
                continue
            colours = {"matched": GREEN, **dict.fromkeys(DISCREPANCY, RED)}
            st.dataframe(pd.DataFrame(selected).style.apply(
                lambda row: [colours.get(row["status"], AMBER)] * len(row), axis=1),
                hide_index=True, width="stretch")

def safe_csv(frame: pd.DataFrame) -> bytes:
    """Stop spreadsheet apps from running document text as a formula."""
    def guard(value):
        value = text(value)
        if value.startswith(("=", "+", "-", "@", "\t", "\r")):
            try:
                float(value)
            except ValueError:
                return "'" + value
        return value
    return frame.map(guard).to_csv(index=False).encode("utf-8-sig")


def page_export() -> None:
    st.header("Export results")
    st.caption("Exports contain the last saved values. Unsaved edits are not included.")
    reviews = {t: review_of(t) for t in LABELS}
    if not any(reviews.values()):
        st.info("Upload a document, or open one from History.")
        return
    result, stale = current_reconciliation(reviews)
    if stale:
        st.warning("The reconciliation is out of date and is left out. Run it again.")
        result = None
    bundle = {t: r for t, r in reviews.items() if r}
    if result:
        bundle["reconciliation"] = result
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    st.download_button("Download all as JSON", json.dumps(bundle, indent=2),
                       f"cargodoc-{stamp}.json", "application/json", type="primary")
    for doc_type, review in reviews.items():
        if not review:
            continue
        data = review["data"]
        header = {f: data.get(f) for f in review["header_fields"]}
        header.update(document_id=review["document_id"],
                      review_status=review["review_status"], revision=review["revision"])
        rows = [{**header, "line_number": i,
                 **{f"line_{f}": line.get(f) for f in review["line_fields"]}}
                for i, line in enumerate(data.get("line_items", []), 1)] or [header]
        st.download_button(f"Download {LABELS[doc_type].lower()} CSV",
                           safe_csv(pd.DataFrame(rows, dtype=object)),
                           f"{doc_type}-{stamp}.csv", "text/csv", key=f"csv-{doc_type}")
    if result:
        rows = [{k: v for k, v in r.items() if k != "types"} for r in result_rows(result)]
        rows += [{"status": "reference", "issues": f"{i['type']}: {i['message']}"}
                 for i in result["reference_issues"]]
        st.download_button("Download reconciliation CSV",
                           safe_csv(pd.DataFrame(rows, dtype=object)),
                           f"reconciliation-{stamp}.csv", "text/csv")
    else:
        st.info("Run reconciliation to include its results.")


def page_history() -> None:
    st.header("Processing history")
    page = st.number_input("Page", min_value=1, value=1)
    records = api("GET", "/api/history", params={"limit": 50, "offset": (page - 1) * 50})
    if not records:
        st.info("No processed documents on this page.")
        return
    st.dataframe(pd.DataFrame([{k: text(v) for k, v in r.items()} for r in records]),
                 hide_index=True, width="stretch")
    by_id = {r["document_id"]: r for r in records}

    def label(document_id):
        record = by_id[document_id]
        return f"{LABELS[record['doc_type']]}: {record['filename']} " \
               f"({record['review_status']}, {document_id[:8]})"

    chosen = st.selectbox("Document", list(by_id), format_func=label)
    record = api("GET", f"/api/documents/{chosen}")
    if st.button("Open for review", type="primary"):
        st.session_state.docs[record["doc_type"]] = {
            "id": chosen, "name": record["filename"], "pdf": None}
        st.session_state.recon = None
        st.success("Opened. Go to 'Review and correct' or 'Reconciliation'.")
    history = api("GET", f"/api/documents/{chosen}/review")["history"]
    st.markdown("**Review history**")
    if history:
        st.dataframe(pd.DataFrame(history), hide_index=True, width="stretch")
    else:
        st.caption("Not reviewed yet.")
    st.markdown("**Saved reconciliations**")
    if not record["reconciliations"]:
        st.caption("None.")
    for saved in record["reconciliations"]:  # newest first
        outcome = saved["result"]["status"].replace("_", " ")
        with st.expander(f"{saved['created_at'][:19]} UTC: {outcome}"):
            st.json(saved)


def main() -> None:
    st.set_page_config(page_title="CargoDoc AI", page_icon="ðŸ“¦", layout="wide")
    st.markdown('''<style>
    div[data-testid="stVerticalBlockBorderWrapper"], div[data-testid="stMetric"] {
        background-color: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 10px;
        box-shadow: 0 1px 3px rgba(15, 23, 42, 0.06);
    }
    section[data-testid="stSidebar"] { border-right: 1px solid #CBD5E1; }
    </style>''', unsafe_allow_html=True)


    st.session_state.setdefault("docs", {})
    st.session_state.setdefault("recon", None)
    pages = {"Upload and extract": page_upload, "Review and correct": page_review,
             "Reconciliation": page_reconciliation, "Export": page_export,
             "History": page_history}
    with st.sidebar:
        st.title("CargoDoc AI")
        st.caption("Document intelligence")
        icons = dict(zip(pages, ["\U0001F4E4", "\U0001F4DD", "\U0001F50D", "\u2B07\uFE0F", "\U0001F558"]))
        choice = st.radio(

            "Navigation",
            list(pages),
            format_func=lambda p: f"{icons[p]}  {p}",
        )
        

        try:
            health = api("GET", "/api/health", timeout=5)
            st.success("Backend connected")
            if not health.get("gemini_key_configured"):
                st.warning("GEMINI_API_KEY is not set, so extraction will fail.")
        except ApiError as exc:
            st.error(str(exc))
        if st.button("Start a new shipment"):
            st.session_state.docs, st.session_state.recon = {}, None
    if "flash" in st.session_state:
        st.success(st.session_state.pop("flash"))
    try:
        pages[choice]()
    except ApiError as exc:
        st.error(str(exc))


main()


