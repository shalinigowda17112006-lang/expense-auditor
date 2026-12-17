"""Data-grounded LedgerLens assistant. Database access stays in Python; the model receives no SQL tools."""
import re
from datetime import date

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased, joinedload

from .models import Alert, Dataset, DuplicateClaim, ExpenseTransaction
from .ai_provider import get_answer_provider


class ChatTurn(BaseModel):
    role: str = Field(pattern="^(user|model)$")
    content: str = Field(min_length=1, max_length=2000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=10)
    dataset_id: int | None = Field(default=None, ge=1)
    date_from: date | None = None
    date_to: date | None = None


def _transaction(row):
    return {
        "id": row.transaction_id,
        "employee_id": row.employee_id,
        "department": row.department.name if row.department else None,
        "date": row.transaction_date.isoformat() if row.transaction_date else None,
        "amount": float(row.amount) if row.amount is not None else None,
        "currency": row.currency,
        "category": row.category,
        "risk": row.risk,
        "anomaly_score": row.anomaly_score,
        "reason": row.anomaly_reason,
        "cluster_id": row.cluster_id,
        "policy_violation": row.policy_violation,
    }


def retrieve_evidence(db: Session, request: ChatRequest) -> tuple[dict, list[dict], str | None]:
    """Return small, allowlisted evidence for one question (never raw_data or receipts)."""
    if not request.message.strip():
        raise HTTPException(422, "Enter a question before sending it.")
    if request.date_from is None or request.date_to is None:
        dates = re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", request.message)
        if len(dates) >= 2:
            try:
                request.date_from = request.date_from or date.fromisoformat(dates[0])
                request.date_to = request.date_to or date.fromisoformat(dates[1])
            except ValueError as exc:
                raise HTTPException(422, "Dates in the question must use YYYY-MM-DD.") from exc
    if request.date_from and request.date_to and request.date_from > request.date_to:
        raise HTTPException(422, "date_from must be on or before date_to.")
    dataset = (db.get(Dataset, request.dataset_id) if request.dataset_id else
               db.scalar(select(Dataset).order_by(Dataset.created_at.desc(), Dataset.id.desc()).limit(1)))
    if dataset is None:
        return {"dataset": None, "transactions": [], "summary": None}, [], "There is no active expense dataset yet. Upload a CSV or Excel file, or load the demo dataset, then ask me again."

    conditions = [ExpenseTransaction.dataset_id == dataset.id]
    if request.date_from:
        conditions.append(ExpenseTransaction.transaction_date >= request.date_from)
    if request.date_to:
        conditions.append(ExpenseTransaction.transaction_date <= request.date_to)
    rows_query = select(ExpenseTransaction).options(joinedload(ExpenseTransaction.employee), joinedload(ExpenseTransaction.department)).where(*conditions)
    message = request.message.strip()
    txn_ids = re.findall(r"\b(?:TXN|TX)[-_]?[A-Z0-9]+(?:#row\d+)?\b|\bT\d{2,}(?:#row\d+)?\b", message, re.I)
    reference_list: list[dict] = []
    selected = []
    if txn_ids:
        target = txn_ids[0]
        row = db.scalar(rows_query.where(ExpenseTransaction.transaction_id == target))
        if row is None:
            return {"dataset": {"id": dataset.id, "filename": dataset.filename}, "transactions": [], "summary": None}, [], f"I couldn't find transaction {target} in the active dataset. Please check the transaction ID."
        selected = [row]
    else:
        valid = [*conditions, ExpenseTransaction.amount.is_not(None)]
        total = db.scalar(select(func.count()).select_from(ExpenseTransaction).where(*conditions)) or 0
        sum_stmt = select(ExpenseTransaction.currency, func.sum(ExpenseTransaction.amount), func.avg(ExpenseTransaction.amount), func.count(ExpenseTransaction.id)).where(*valid).group_by(ExpenseTransaction.currency)
        currency_totals = [{"currency": c, "total": float(s or 0), "average": float(a or 0), "valid_transactions": n} for c, s, a, n in db.execute(sum_stmt)]
        if "employee" in message.lower() or "who spent" in message.lower():
            # Join the existing employee relation to return only compact, grouped totals.
            from .models import Employee
            employee_stmt = (select(Employee.employee_id, Employee.name, func.sum(ExpenseTransaction.amount), func.count(ExpenseTransaction.id))
                .join(ExpenseTransaction, ExpenseTransaction.employee_id == Employee.employee_id).where(*valid)
                .group_by(Employee.employee_id, Employee.name).order_by(func.sum(ExpenseTransaction.amount).desc()).limit(10))
            employees = [{"employee_id": eid, "employee": name, "total": float(amount or 0), "count": count} for eid, name, amount, count in db.execute(employee_stmt)]
        else:
            employees = []
        category_stmt = (select(ExpenseTransaction.category, ExpenseTransaction.currency, func.sum(ExpenseTransaction.amount), func.count(ExpenseTransaction.id))
            .where(*valid).group_by(ExpenseTransaction.category, ExpenseTransaction.currency).order_by(func.sum(ExpenseTransaction.amount).desc()).limit(12))
        categories = [{"category": c, "currency": currency, "total": float(amount or 0), "count": count} for c, currency, amount, count in db.execute(category_stmt)]
        suspicious = ("suspicious" in message.lower() or "anomal" in message.lower() or "risk" in message.lower()
                      or "highest-risk" in message.lower() or "highest risk" in message.lower() or "audit" in message.lower()
                      or "pattern" in message.lower() or "cluster" in message.lower() or "isolation forest" in message.lower()
                      or "k-means" in message.lower() or "duplicate" in message.lower() or "high value" in message.lower()
                      or "highest amount" in message.lower() or "unusually high" in message.lower())
        if suspicious:
            selected = list(db.scalars(rows_query.where(ExpenseTransaction.risk.in_(["review", "high"])).order_by(ExpenseTransaction.anomaly_score.desc().nullslast(), ExpenseTransaction.id).limit(10)).unique())
        else:
            selected = list(db.scalars(rows_query.order_by(ExpenseTransaction.transaction_date.desc().nullslast()).limit(8)).unique())
        duplicate_pairs = []
        if "duplicate" in message.lower() or "audit" in message.lower():
            left_tx = aliased(ExpenseTransaction)
            right_tx = aliased(ExpenseTransaction)
            pairs = db.execute(select(DuplicateClaim, left_tx, right_tx)
                .join(left_tx, DuplicateClaim.transaction_a_id == left_tx.id)
                .join(right_tx, DuplicateClaim.transaction_b_id == right_tx.id)
                .where(DuplicateClaim.dataset_id == dataset.id).limit(10)).all()
            duplicate_pairs = [{"case_id": p[0].id, "transaction_a": p[1].transaction_id, "transaction_b": p[2].transaction_id,
                                "match_type": p[0].match_type, "status": p[0].status, "match_score": p[0].match_score} for p in pairs]
        summary = {"transaction_count": total, "valid_amount_totals_by_currency": currency_totals, "top_categories": categories, "top_employees": employees,
                   "analysis": dataset.analysis_summary or {}, "alerts_open": db.scalar(select(func.count(Alert.id)).where(Alert.dataset_id == dataset.id, Alert.status == "open")) or 0,
                   "policy_violations": db.scalar(select(func.count(ExpenseTransaction.id)).where(*conditions, ExpenseTransaction.policy_violation.is_(True))) or 0,
                   "duplicates": duplicate_pairs, "date_from": request.date_from.isoformat() if request.date_from else None, "date_to": request.date_to.isoformat() if request.date_to else None}
    evidence = [_transaction(row) for row in selected]
    reference_list = [{"transaction_id": row.transaction_id, "risk": row.risk} for row in selected]
    return {"dataset": {"id": dataset.id, "filename": dataset.filename, "created_at": dataset.created_at.isoformat() if dataset.created_at else None},
            "summary": summary if not txn_ids else None, "transactions": evidence}, reference_list, None


async def answer_chat(request: ChatRequest, evidence: dict) -> str:
    history = [{"role": turn.role, "content": turn.content} for turn in request.history]
    return await get_answer_provider().generate(request.message, history, evidence)
