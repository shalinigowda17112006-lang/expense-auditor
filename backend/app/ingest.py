from datetime import date, datetime
import math
import re

import numpy as np
import pandas as pd


ALIASES = {
    "transaction_id": ("transaction_id", "transactionid", "txn_id", "id"),
    "employee_id": ("employee_id", "employeeid", "staff_id", "employee"),
    "employee_name": ("employee_name", "name", "staff_name"),
    "department": ("department", "dept"),
    "transaction_date": ("transaction_date", "date", "expense_date", "claim_date"),
    "amount": ("amount", "transaction_amount", "expense_amount", "total", "value"),
    "currency": ("currency",),
    "category": ("category", "expense_category", "type"),
    "payment_method": ("payment_method", "payment"),
    "description": ("description", "business_purpose", "purpose", "memo"),
    "invoice": ("invoice", "invoice_number", "receipt_id", "receipt"),
}


def clean_header(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")


def read_dataframe(filename: str, content: bytes) -> pd.DataFrame:
    lower = filename.lower()
    if lower.endswith(".csv"):
        try:
            return pd.read_csv(pd.io.common.BytesIO(content), encoding="utf-8-sig")
        except UnicodeDecodeError:
            return pd.read_csv(pd.io.common.BytesIO(content), encoding="latin-1")
    if lower.endswith((".xlsx", ".xls")):
        return pd.read_excel(pd.io.common.BytesIO(content))
    raise ValueError("Upload a CSV or Excel workbook (.csv, .xlsx, .xls).")


def normalize_records(frame: pd.DataFrame) -> tuple[list[dict], list[dict]]:
    if frame.empty:
        raise ValueError("The uploaded file has no expense rows.")
    if len(frame) > 100_000:
        raise ValueError("A dataset may contain at most 100,000 rows.")
    frame = frame.copy()
    frame.columns = [clean_header(c) for c in frame.columns]
    if not any(alias in frame.columns for alias in ALIASES["amount"]):
        raise ValueError("A required amount column was not found. Accepted names include Amount and Expense Amount.")
    available = set(frame.columns)
    columns = [{"source": c, "recognized_as": key} for key, names in ALIASES.items() for c in names if c in available]
    output = []
    for index, series in frame.iterrows():
        source = {str(k): (None if pd.isna(v) else (v.isoformat() if isinstance(v, (date, datetime, pd.Timestamp)) else str(v))) for k, v in series.items()}
        def value(field: str):
            for alias in ALIASES[field]:
                if alias in series.index:
                    v = series[alias]
                    if pd.isna(v) or str(v).strip() == "":
                        continue
                    return v
            return None

        errors = []
        txn_id = value("transaction_id")
        employee_id = value("employee_id")
        if txn_id is None:
            txn_id = f"TXN{index + 1:05d}"
            errors.append("Transaction ID was missing; a row ID was generated.")
        if employee_id is None:
            employee_id = "Unknown"
            errors.append("Employee ID is missing.")
        amount_value = value("amount")
        amount = None
        if amount_value is not None:
            try:
                cleaned = re.sub(r"[^0-9.\-]", "", str(amount_value).replace(",", ""))
                amount = float(cleaned)
                if not math.isfinite(amount) or amount < 0:
                    raise ValueError
                amount = round(amount, 2)
            except (TypeError, ValueError):
                amount = None
                errors.append("Amount is invalid or negative.")
        else:
            errors.append("Amount is missing.")
        date_value = value("transaction_date")
        txn_date = None
        if date_value is not None:
            parsed = pd.to_datetime(date_value, errors="coerce", dayfirst=False)
            if not pd.isna(parsed):
                txn_date = parsed.date()
            else:
                errors.append("Transaction date could not be parsed.")
        else:
            errors.append("Transaction date is missing.")
        output.append({
            "transaction_id": str(txn_id).strip(),
            "employee_id": str(employee_id).strip(),
            "employee_name": str(value("employee_name")).strip() if value("employee_name") is not None else None,
            "department": str(value("department")).strip() if value("department") is not None else "Unassigned",
            "transaction_date": txn_date,
            "amount": amount,
            "currency": str(value("currency") or "INR").upper()[:8],
            "category": str(value("category") or "Other").strip()[:160],
            "payment_method": str(value("payment_method")).strip() if value("payment_method") is not None else None,
            "description": str(value("description")).strip() if value("description") is not None else None,
            "invoice": str(value("invoice")).strip() if value("invoice") is not None else None,
            "raw_data": source,
            "validation_errors": errors,
        })
    ids = [r["transaction_id"] for r in output]
    duplicates = {item for item in ids if ids.count(item) > 1}
    if duplicates:
        for r in output:
            if r["transaction_id"] in duplicates:
                r["validation_errors"].append("Transaction ID repeats within this dataset.")
    return output, columns
