from contextlib import asynccontextmanager
from datetime import date
import io
import os
from pathlib import Path

import pandas as pd
from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, joinedload

from .analysis import DEFAULT_POLICIES, run_analysis
from .chat_service import ChatRequest, answer_chat, retrieve_evidence
from .database import Base, engine, get_db
from .ingest import normalize_records, read_dataframe
from .models import Alert, AuditReview, Dataset, Department, DuplicateClaim, Employee, ExpenseTransaction, PolicyRule


class PolicyInput(BaseModel):
    category: str = Field(min_length=1, max_length=160)
    limit_amount: float = Field(ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=8)
    enabled: bool = True


class ReviewInput(BaseModel):
    status: str = Field(pattern="^(open|under_review|resolved|dismissed)$")
    note: str | None = Field(default=None, max_length=10000)
    reviewer: str | None = Field(default=None, max_length=240)


class DuplicateInput(BaseModel):
    status: str = Field(pattern="^(open|confirmed|dismissed)$")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if os.getenv("AUTO_CREATE_SCHEMA", "false").lower() == "true":
        Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="LedgerLens Expense Auditor API", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS", "*").split(","), allow_methods=["*"], allow_headers=["*"])


def current_dataset(db: Session, dataset_id: int | None = None) -> Dataset:
    ds = db.get(Dataset, dataset_id) if dataset_id else db.scalar(select(Dataset).order_by(Dataset.created_at.desc(), Dataset.id.desc()).limit(1))
    if ds is None:
        raise HTTPException(404, "No dataset is available. Upload an expense file or load the demo dataset.")
    return ds


def transaction_query():
    return select(ExpenseTransaction).options(joinedload(ExpenseTransaction.employee), joinedload(ExpenseTransaction.department))


def serialize_transaction(row: ExpenseTransaction) -> dict:
    return {
        "id": row.transaction_id, "database_id": row.id, "dataset_id": row.dataset_id,
        "employee_id": row.employee_id, "employee_name": row.employee.name if row.employee else None,
        "department": row.department.name if row.department else "Unassigned",
        "date": row.transaction_date.isoformat() if row.transaction_date else None,
        "amount": float(row.amount) if row.amount is not None else None, "currency": row.currency,
        "category": row.category, "payment_method": row.payment_method, "description": row.description,
        "invoice": row.invoice, "score": row.anomaly_score, "risk": row.risk,
        "reason": row.anomaly_reason, "cluster_id": row.cluster_id, "model": row.model_name,
        "policy_violation": row.policy_violation, "validation_errors": row.validation_errors or [],
        "raw_data": row.raw_data or {},
    }


def serialize_policy(p: PolicyRule) -> dict:
    return {"category": p.category, "limit_amount": float(p.limit_amount), "currency": p.currency, "enabled": p.enabled}


def get_or_create_org(db: Session, item: dict, employee_cache: dict[str, Employee]) -> tuple[Employee, Department]:
    department = db.scalar(select(Department).where(Department.name == item["department"]))
    if department is None:
        department = Department(name=item["department"][:160])
        db.add(department)
        db.flush()
    employee = employee_cache.get(item["employee_id"]) or db.get(Employee, item["employee_id"])
    if employee is None:
        employee = Employee(employee_id=item["employee_id"][:160], name=item["employee_name"], department_id=department.id)
        db.add(employee)
    else:
        if item["employee_name"]:
            employee.name = item["employee_name"][:240]
        employee.department_id = department.id
    employee_cache[item["employee_id"]] = employee
    return employee, department


def persist_dataset(db: Session, filename: str, records: list[dict], columns: list[dict], source: str = "upload") -> Dataset:
    ds = Dataset(filename=filename[:500], source=source, row_count=len(records), columns=columns)
    db.add(ds)
    db.flush()
    seen: dict[str, int] = {}
    employee_cache: dict[str, Employee] = {}
    for item in records:
        original_id = item["transaction_id"]
        seen[original_id] = seen.get(original_id, 0) + 1
        if seen[original_id] > 1:
            item["validation_errors"].append("Transaction ID repeats within this dataset; a unique row ID was assigned.")
            item["transaction_id"] = f"{original_id}#row{seen[original_id]}"[:180]
        employee, department = get_or_create_org(db, item, employee_cache)
        db.add(ExpenseTransaction(dataset_id=ds.id, transaction_id=item["transaction_id"], employee_id=employee.employee_id,
            department_id=department.id, transaction_date=item["transaction_date"], amount=item["amount"], currency=item["currency"],
            category=item["category"], payment_method=item["payment_method"], description=item["description"], invoice=item["invoice"],
            raw_data=item["raw_data"], validation_errors=item["validation_errors"]))
    db.flush()
    return ds


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(select(1))
    except Exception as exc:
        raise HTTPException(503, "Database is unavailable.") from exc
    return {"status": "ok", "database": "connected", "version": app.version}


@app.post("/api/chat")
async def chat_assistant(request: ChatRequest, db: Session = Depends(get_db)):
    evidence, references, immediate_answer = retrieve_evidence(db, request)
    answer = immediate_answer if immediate_answer is not None else await answer_chat(request, evidence)
    return {"answer": answer, "references": references, "structured_data": evidence.get("summary")}


@app.get("/api/bootstrap")
def bootstrap(db: Session = Depends(get_db)):
    ds = db.scalar(select(Dataset).order_by(Dataset.created_at.desc(), Dataset.id.desc()).limit(1))
    policies = list(db.scalars(select(PolicyRule).order_by(PolicyRule.category)))
    return {"dataset": {"id": ds.id, "filename": ds.filename, "source": ds.source, "row_count": ds.row_count, "columns": ds.columns, "analysis_summary": ds.analysis_summary} if ds else None,
            "policies": [serialize_policy(p) for p in policies]}


@app.post("/api/uploads")
async def upload_dataset(file: UploadFile = File(...), db: Session = Depends(get_db)):
    filename = Path(file.filename or "expenses.csv").name
    if not filename.lower().endswith((".csv", ".xlsx", ".xls")):
        raise HTTPException(415, "Only CSV and Excel files are supported.")
    content = await file.read(25 * 1024 * 1024 + 1)
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(413, "Upload is over the 25 MB limit.")
    try:
        frame = read_dataframe(filename, content)
        records, columns = normalize_records(frame)
        ds = persist_dataset(db, filename, records, columns)
        result = run_analysis(db, ds.id)
        ds.analysis_summary = result
        db.commit()
        return {"dataset": {"id": ds.id, "filename": ds.filename, "source": ds.source, "row_count": ds.row_count, "columns": ds.columns, "analysis_summary": result},
                "processing": result, "data_quality": {"rows": len(records), "invalid_amounts": sum(r["amount"] is None for r in records),
                "invalid_dates": sum(r["transaction_date"] is None for r in records), "rows_with_warnings": sum(bool(r["validation_errors"]) for r in records),
                "missing_values": {field: sum(any(field in error.lower() and "missing" in error.lower() for error in r["validation_errors"]) for r in records)
                                   for field in ("transaction_id", "employee_id", "transaction_date", "amount", "category")}}}
    except (ValueError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        db.rollback()
        raise HTTPException(422, f"Unable to process dataset: {exc}") from exc


@app.post("/api/datasets/demo")
def load_demo(db: Session = Depends(get_db)):
    employees = [("E01", "Aarav Mehta", "Engineering"), ("E02", "Isha Kapoor", "Marketing"), ("E03", "Rohan Das", "Sales"),
                 ("E04", "Meera Iyer", "Finance"), ("E05", "Kabir Shah", "Engineering"), ("E06", "Ananya Rao", "People"),
                 ("E07", "Vivaan Nair", "Sales"), ("E08", "Sara Thomas", "Marketing")]
    categories = ["Travel", "Accommodation", "Food", "Transport", "Supplies", "Client Meeting"]
    pools = [[2500, 4200, 8500, 12000, 18000], [3500, 6500, 9500, 12000], [450, 800, 1200, 1600, 2200],
             [350, 600, 950, 1400], [900, 1800, 3500, 5200], [1200, 2400, 3900, 5200]]
    data = []
    for i in range(42):
        employee_id, employee_name, department = employees[(i * 5 + i // 4) % len(employees)]
        category = categories[(i * 3 + i // 3) % len(categories)]
        amount = pools[categories.index(category)][(i * 5 + i // 2) % len(pools[categories.index(category)])]
        day = pd.Timestamp("2026-01-05") + pd.Timedelta(days=(i * 9) % 300)
        data.append({"transaction_id": f"TXN{i+1:03}", "employee_id": employee_id, "employee_name": employee_name, "department": department,
            "transaction_date": day.date(), "amount": float(amount), "currency": "INR", "category": category,
            "payment_method": "Corporate card" if i % 2 else "Reimbursement", "description": ["Team planning", "Client visit", "Regional sales meeting", "Office supplies"][i % 4],
            "invoice": f"INV-{i+1}", "raw_data": {}, "validation_errors": []})
    # Synthetic examples are intentionally illustrative: the model, not these labels, assigns review priority.
    data[2]["amount"] = 75000.0
    data[2]["description"] = "International client visit"
    data[4]["amount"] = 35000.0
    data[4]["category"] = "Accommodation"
    data[1]["amount"] = data[3]["amount"] = 2500.0
    data[1]["category"] = data[3]["category"] = "Food"
    data[3]["transaction_date"] = data[1]["transaction_date"]
    data[3]["employee_id"] = data[1]["employee_id"]
    data[3]["employee_name"] = data[1]["employee_name"]
    data[3]["department"] = data[1]["department"]
    data[3]["invoice"] = data[1]["invoice"]
    data[3]["description"] = data[1]["description"] = "Team lunch"
    columns = [{"source": "synthetic sample", "recognized_as": "illustrative data"}]
    try:
        ds = persist_dataset(db, "synthetic-demo.csv", data, columns, "synthetic_demo")
        result = run_analysis(db, ds.id)
        ds.analysis_summary = result
        db.commit()
        return {"dataset": {"id": ds.id, "filename": ds.filename, "source": ds.source, "row_count": ds.row_count, "columns": ds.columns, "analysis_summary": result}, "processing": result}
    except Exception:
        db.rollback()
        raise


@app.get("/api/transactions")
def list_transactions(dataset_id: int | None = None, q: str | None = None, department: str | None = None, category: str | None = None,
                     risk: str | None = None, date_from: date | None = None, date_to: date | None = None,
                     sort_by: str = Query("date", pattern="^(date|amount)$"), order: str = Query("desc", pattern="^(asc|desc)$"),
                     page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=10000), db: Session = Depends(get_db)):
    ds = current_dataset(db, dataset_id)
    stmt = transaction_query().where(ExpenseTransaction.dataset_id == ds.id)
    if q:
        term = f"%{q.strip()}%"
        stmt = stmt.join(Employee).where((ExpenseTransaction.transaction_id.ilike(term)) | (ExpenseTransaction.employee_id.ilike(term)) | (Employee.name.ilike(term)) | (ExpenseTransaction.description.ilike(term)))
    if department: stmt = stmt.join(Department).where(Department.name == department)
    if category: stmt = stmt.where(ExpenseTransaction.category == category)
    if risk: stmt = stmt.where(ExpenseTransaction.risk == risk)
    if date_from: stmt = stmt.where(ExpenseTransaction.transaction_date >= date_from)
    if date_to: stmt = stmt.where(ExpenseTransaction.transaction_date <= date_to)
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    sort_column = ExpenseTransaction.amount if sort_by == "amount" else ExpenseTransaction.transaction_date
    sort_column = sort_column.desc().nullslast() if order == "desc" else sort_column.asc().nullsfirst()
    items = list(db.scalars(stmt.order_by(sort_column, ExpenseTransaction.id.desc()).offset((page-1)*page_size).limit(page_size)).unique())
    return {"items": [serialize_transaction(x) for x in items], "total": total, "page": page, "page_size": page_size, "dataset_id": ds.id}


@app.get("/api/transactions/{transaction_id}")
def transaction_detail(transaction_id: str, dataset_id: int | None = None, db: Session = Depends(get_db)):
    ds = current_dataset(db, dataset_id)
    row = db.scalar(transaction_query().where(ExpenseTransaction.dataset_id == ds.id, ExpenseTransaction.transaction_id == transaction_id))
    if row is None: raise HTTPException(404, "Transaction not found.")
    return serialize_transaction(row)


@app.post("/api/datasets/{dataset_id}/analyze")
def analyze_dataset(dataset_id: int, db: Session = Depends(get_db)):
    ds = current_dataset(db, dataset_id)
    try:
        result = run_analysis(db, dataset_id)
        ds.analysis_summary = result
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


@app.get("/api/dashboard")
def dashboard(dataset_id: int | None = None, db: Session = Depends(get_db)):
    ds = current_dataset(db, dataset_id)
    txs = list(db.scalars(transaction_query().where(ExpenseTransaction.dataset_id == ds.id)).unique())
    valid = [t for t in txs if t.amount is not None]
    total = sum(float(t.amount) for t in valid)
    categories, departments, months, employees, risks = {}, {}, {}, {}, {"normal": 0, "review": 0, "high": 0}
    for t in valid:
        categories[t.category] = categories.get(t.category, 0) + float(t.amount)
        dep = t.department.name if t.department else "Unassigned"
        departments[dep] = departments.get(dep, 0) + float(t.amount)
        employee = t.employee.name if t.employee and t.employee.name else t.employee_id
        employees[employee] = employees.get(employee, 0) + float(t.amount)
        if t.transaction_date:
            key = t.transaction_date.strftime("%Y-%m")
            months[key] = months.get(key, 0) + float(t.amount)
        risks[t.risk] = risks.get(t.risk, 0) + 1
    anomalies = sum(t.risk != "normal" for t in txs)
    duplicates = db.scalar(select(func.count()).select_from(DuplicateClaim).where(DuplicateClaim.dataset_id == ds.id)) or 0
    alerts = db.scalar(select(func.count()).select_from(Alert).where(Alert.dataset_id == ds.id, Alert.status.in_(["open", "under_review"]))) or 0
    return {"dataset": {"id": ds.id, "filename": ds.filename, "source": ds.source, "row_count": ds.row_count},
        "total_transactions": len(txs), "valid_transactions": len(valid), "total_expenses": round(total, 2),
        "normal_transactions": risks.get("normal", 0), "review_transactions": risks.get("review", 0),
        "high_priority_transactions": risks.get("high", 0), "flagged_transactions": anomalies,
        "duplicate_pairs": duplicates, "policy_violations": sum(t.policy_violation for t in txs), "open_alerts": alerts,
        "by_category": [{"name": k, "amount": round(v, 2)} for k, v in sorted(categories.items(), key=lambda x: -x[1])],
        "by_department": [{"name": k, "amount": round(v, 2)} for k, v in sorted(departments.items(), key=lambda x: -x[1])],
        "monthly": [{"month": k, "amount": round(v, 2)} for k, v in sorted(months.items())],
        "top_employees": [{"name": k, "amount": round(v, 2)} for k, v in sorted(employees.items(), key=lambda x: -x[1])[:10]],
        "risk_distribution": risks,
        "recent_alerts": [serialize_transaction(t) for t in sorted((t for t in txs if t.risk != "normal"), key=lambda x: x.anomaly_score or 0, reverse=True)[:8]]}


@app.get("/api/anomalies")
def anomalies(dataset_id: int | None = None, db: Session = Depends(get_db)):
    ds = current_dataset(db, dataset_id)
    items = list(db.scalars(transaction_query().where(ExpenseTransaction.dataset_id == ds.id, ExpenseTransaction.risk != "normal").order_by(ExpenseTransaction.anomaly_score.desc())))
    return {"items": [serialize_transaction(t) for t in items], "total": len(items)}


@app.get("/api/duplicates")
def duplicates(dataset_id: int | None = None, status: str | None = None, db: Session = Depends(get_db)):
    ds = current_dataset(db, dataset_id)
    stmt = select(DuplicateClaim).where(DuplicateClaim.dataset_id == ds.id)
    if status: stmt = stmt.where(DuplicateClaim.status == status)
    out = []
    for pair in db.scalars(stmt.order_by(DuplicateClaim.created_at.desc())):
        a = db.scalar(transaction_query().where(ExpenseTransaction.id == pair.transaction_a_id))
        b = db.scalar(transaction_query().where(ExpenseTransaction.id == pair.transaction_b_id))
        out.append({"id": pair.id, "match_type": pair.match_type, "match_score": pair.match_score, "matching_fields": pair.matching_fields,
                    "status": pair.status, "original": serialize_transaction(a), "suspected": serialize_transaction(b)})
    return {"items": out, "total": len(out)}


@app.patch("/api/duplicates/{duplicate_id}")
def update_duplicate(duplicate_id: int, payload: DuplicateInput, db: Session = Depends(get_db)):
    pair = db.get(DuplicateClaim, duplicate_id)
    if not pair: raise HTTPException(404, "Duplicate pair not found.")
    pair.status = payload.status
    db.commit()
    return {"id": pair.id, "status": pair.status}


@app.get("/api/policies")
def get_policies(db: Session = Depends(get_db)):
    for category, limit in DEFAULT_POLICIES.items():
        if db.scalar(select(PolicyRule).where(PolicyRule.category == category)) is None:
            db.add(PolicyRule(category=category, limit_amount=limit, currency="INR", enabled=True))
    db.commit()
    return {"items": [serialize_policy(p) for p in db.scalars(select(PolicyRule).order_by(PolicyRule.category))]}


@app.put("/api/policies")
def put_policies(items: list[PolicyInput], db: Session = Depends(get_db)):
    for item in items:
        category = item.category.strip()
        policy = db.scalar(select(PolicyRule).where(PolicyRule.category == category))
        if policy is None:
            policy = PolicyRule(category=category, limit_amount=item.limit_amount, currency=item.currency.upper(), enabled=item.enabled)
            db.add(policy)
        else:
            policy.limit_amount, policy.currency, policy.enabled = item.limit_amount, item.currency.upper(), item.enabled
    db.commit()
    # Re-evaluate policy checks only; do not alter model scores.
    ds = db.scalar(select(Dataset).order_by(Dataset.created_at.desc(), Dataset.id.desc()).limit(1))
    if ds:
        policies = {p.category: float(p.limit_amount) for p in db.scalars(select(PolicyRule).where(PolicyRule.enabled.is_(True)))}
        for t in db.scalars(select(ExpenseTransaction).where(ExpenseTransaction.dataset_id == ds.id)):
            t.policy_violation = bool(t.amount is not None and float(t.amount) > policies.get(t.category, float("inf")))
        db.commit()
    return {"items": [serialize_policy(p) for p in db.scalars(select(PolicyRule).order_by(PolicyRule.category))]}


@app.get("/api/employees")
def employees(dataset_id: int | None = None, q: str | None = None, db: Session = Depends(get_db)):
    ds = current_dataset(db, dataset_id)
    txs = list(db.scalars(transaction_query().where(ExpenseTransaction.dataset_id == ds.id)).unique())
    grouped = {}
    for t in txs:
        e = grouped.setdefault(t.employee_id, {"employee_id": t.employee_id, "name": t.employee.name if t.employee else None,
            "department": t.department.name if t.department else "Unassigned", "total_expenses": 0.0, "transaction_count": 0,
            "flagged_count": 0, "categories": {}, "category_totals": {}, "transactions": []})
        if t.amount is not None: e["total_expenses"] += float(t.amount)
        e["transaction_count"] += 1
        e["flagged_count"] += t.risk != "normal"
        e["categories"][t.category] = e["categories"].get(t.category, 0) + 1
        if t.amount is not None:
            e["category_totals"][t.category] = e["category_totals"].get(t.category, 0.0) + float(t.amount)
        e["transactions"].append(serialize_transaction(t))
    output = list(grouped.values())
    if q: output = [e for e in output if q.casefold() in (e["name"] or e["employee_id"]).casefold()]
    dept_categories: dict[str, dict[str, list[float]]] = {}
    for transaction in txs:
        if transaction.amount is None:
            continue
        key = transaction.department.name if transaction.department else "Unassigned"
        cell = dept_categories.setdefault(key, {}).setdefault(transaction.category, [0.0, 0])
        cell[0] += float(transaction.amount)
        cell[1] += 1
    for e in output:
        e["average_transaction"] = round(e["total_expenses"] / e["transaction_count"], 2) if e["transaction_count"] else 0
        e["category_averages"] = {k: round(v / e["categories"].get(k, 1), 2) for k, v in e["category_totals"].items()}
        e["department_category_average"] = {k: round(v[0] / v[1], 2) for k, v in dept_categories.get(e["department"], {}).items() if v[1]}
    return {"items": sorted(output, key=lambda e: e["total_expenses"], reverse=True), "total": len(output)}


@app.get("/api/clusters")
def clusters(dataset_id: int | None = None, db: Session = Depends(get_db)):
    ds = current_dataset(db, dataset_id)
    rows = list(db.scalars(select(ExpenseTransaction).where(ExpenseTransaction.dataset_id == ds.id, ExpenseTransaction.cluster_id.is_not(None))))
    grouped: dict[int, dict] = {}
    for row in rows:
        group = grouped.setdefault(row.cluster_id, {"cluster_id": row.cluster_id, "transactions": 0, "total_expenses": 0.0, "categories": {}, "departments": {}})
        group["transactions"] += 1
        group["total_expenses"] += float(row.amount or 0)
        group["categories"][row.category] = group["categories"].get(row.category, 0) + 1
        department = row.department.name if row.department else "Unassigned"
        group["departments"][department] = group["departments"].get(department, 0) + 1
    return {"items": sorted(grouped.values(), key=lambda x: x["cluster_id"]), "total": len(grouped)}


@app.get("/api/employees/{employee_id}")
def employee_detail(employee_id: str, dataset_id: int | None = None, db: Session = Depends(get_db)):
    result = employees(dataset_id, None, db)
    item = next((e for e in result["items"] if e["employee_id"] == employee_id), None)
    if item is None: raise HTTPException(404, "Employee not found in this dataset.")
    department_rows = [t for t in result["items"] if t["department"] == item["department"]]
    peer_total = sum(e["total_expenses"] for e in department_rows)
    peer_count = sum(e["transaction_count"] for e in department_rows)
    item["department_average_transaction"] = round(peer_total / peer_count, 2) if peer_count else 0
    return item


@app.get("/api/alerts")
def list_alerts(dataset_id: int | None = None, priority: str | None = None, status: str | None = None, db: Session = Depends(get_db)):
    ds = current_dataset(db, dataset_id)
    stmt = select(Alert).where(Alert.dataset_id == ds.id)
    if priority: stmt = stmt.where(Alert.priority == priority)
    if status: stmt = stmt.where(Alert.status == status)
    output = []
    for a in db.scalars(stmt.order_by(Alert.created_at.desc())):
        tx = db.scalar(transaction_query().where(ExpenseTransaction.id == a.transaction_id))
        review = db.scalar(select(AuditReview).where(AuditReview.transaction_id == a.transaction_id))
        output.append({"id": a.id, "priority": a.priority, "reason": a.reason, "suggested_action": a.suggested_action,
            "status": a.status, "note": review.note if review else None, "transaction": serialize_transaction(tx), "created_at": a.created_at.isoformat()})
    return {"items": output, "total": len(output)}


@app.patch("/api/alerts/{alert_id}")
def update_alert(alert_id: int, payload: ReviewInput, db: Session = Depends(get_db)):
    alert = db.get(Alert, alert_id)
    if not alert: raise HTTPException(404, "Alert not found.")
    alert.status = payload.status
    review = db.scalar(select(AuditReview).where(AuditReview.transaction_id == alert.transaction_id))
    if review is None:
        review = AuditReview(transaction_id=alert.transaction_id)
        db.add(review)
    review.status, review.note, review.reviewer = payload.status, payload.note, payload.reviewer
    db.commit()
    return {"id": alert.id, "status": alert.status, "note": review.note}


@app.get("/api/reports/{report_type}")
def report(report_type: str, dataset_id: int | None = None, date_from: date | None = None, date_to: date | None = None, format: str = "json", db: Session = Depends(get_db)):
    if report_type not in {"overall", "department", "category", "anomalies", "duplicates", "employees", "policies"}:
        raise HTTPException(404, "Unknown report type.")
    ds = current_dataset(db, dataset_id)
    txs = list(db.scalars(transaction_query().where(ExpenseTransaction.dataset_id == ds.id)).unique())
    txs = [t for t in txs if (date_from is None or t.transaction_date and t.transaction_date >= date_from) and (date_to is None or t.transaction_date and t.transaction_date <= date_to)]
    output = []
    if report_type == "overall":
        output = [{"metric": "transactions", "value": len(txs)}, {"metric": "total_expenses", "value": sum(float(t.amount or 0) for t in txs)},
                  {"metric": "potential_anomalies", "value": sum(t.risk != "normal" for t in txs)}, {"metric": "policy_violations", "value": sum(t.policy_violation for t in txs)}]
    elif report_type in {"department", "category", "employees"}:
        key = "department" if report_type == "department" else "category" if report_type == "category" else "employee"
        groups = {}
        for t in txs:
            name = (t.department.name if t.department else "Unassigned") if key == "department" else t.category if key == "category" else (t.employee.name if t.employee and t.employee.name else t.employee_id)
            item = groups.setdefault(name, {"name": name, "transactions": 0, "total_expenses": 0.0, "potential_anomalies": 0})
            item["transactions"] += 1; item["total_expenses"] += float(t.amount or 0); item["potential_anomalies"] += t.risk != "normal"
        output = list(groups.values())
    elif report_type == "anomalies":
        output = [serialize_transaction(t) for t in txs if t.risk != "normal"]
    elif report_type == "policies":
        output = [serialize_transaction(t) for t in txs if t.policy_violation]
    elif report_type == "duplicates":
        output = duplicates(ds.id, None, db)["items"]
        output = [p for p in output if (date_from is None or p["original"]["date"] and p["original"]["date"] >= date_from.isoformat())
                  and (date_to is None or p["original"]["date"] and p["original"]["date"] <= date_to.isoformat())]
    elif report_type == "employees":
        output = employees(ds.id, None, db)["items"]
    if format == "csv":
        frame = pd.json_normalize(output)
        return Response(content=frame.to_csv(index=False), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=ledgerlens-{report_type}.csv"})
    return {"report_type": report_type, "dataset_id": ds.id, "date_from": date_from.isoformat() if date_from else None, "date_to": date_to.isoformat() if date_to else None, "items": output}


@app.delete("/api/workspace")
def clear_workspace(db: Session = Depends(get_db)):
    db.execute(delete(Dataset))
    db.execute(delete(AuditReview))
    db.execute(delete(Alert))
    db.execute(delete(DuplicateClaim))
    db.execute(delete(ExpenseTransaction))
    db.execute(delete(Employee))
    db.execute(delete(Department))
    db.commit()
    return {"deleted": True}


FRONTEND = Path(__file__).resolve().parents[2]
if (FRONTEND / "index.html").exists():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
