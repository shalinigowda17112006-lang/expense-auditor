from difflib import SequenceMatcher

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .models import Alert, Department, DuplicateClaim, Employee, ExpenseTransaction, PolicyRule


DEFAULT_POLICIES = {"Travel": 50000, "Accommodation": 18000, "Food": 4000, "Transport": 6000, "Supplies": 15000, "Client Meeting": 10000, "Other": 12000}


def _features(records: list[ExpenseTransaction]) -> pd.DataFrame:
    frame = pd.DataFrame([{
        "amount": float(r.amount), "employee_id": r.employee_id, "category": r.category,
        "department": r.department.name if r.department else "Unassigned",
        "date": r.transaction_date,
    } for r in records])
    frame["log_amount"] = np.log1p(frame["amount"].clip(lower=0))
    for key in ("employee_id", "category", "department"):
        grouped = frame.groupby(key)["amount"]
        means, stds = grouped.transform("mean"), grouped.transform("std").fillna(0)
        denominator = stds.mask(stds == 0, means.abs().replace(0, 1))
        frame[f"{key}_relative"] = np.log1p((frame["amount"] - means).abs() / denominator)
    freq = frame.groupby("employee_id")["amount"].transform("count")
    frame["claim_frequency"] = np.log1p(freq)
    dates = pd.to_datetime(frame["date"])
    frame["weekday"] = dates.dt.dayofweek / 6
    frame["month"] = dates.dt.month / 12
    categorical = pd.get_dummies(frame[["category", "department"]], dtype=float)
    numeric = frame[["log_amount", "employee_id_relative", "category_relative", "department_relative", "claim_frequency", "weekday", "month"]]
    return pd.concat([numeric, categorical], axis=1).replace([np.inf, -np.inf], 0).fillna(0)


def _similarity(a: str | None, b: str | None) -> float:
    return SequenceMatcher(None, (a or "").casefold().strip(), (b or "").casefold().strip()).ratio()


def run_analysis(db: Session, dataset_id: int) -> dict:
    records = list(db.scalars(select(ExpenseTransaction).where(ExpenseTransaction.dataset_id == dataset_id).order_by(ExpenseTransaction.id)))
    valid = [r for r in records if r.amount is not None and float(r.amount) >= 0 and r.transaction_date is not None]
    if not records:
        return {"analyzed": 0, "anomalies": 0, "clusters": 0}

    default_existing = {p.category for p in db.scalars(select(PolicyRule))}
    for category, limit in DEFAULT_POLICIES.items():
        if category not in default_existing:
            db.add(PolicyRule(category=category, limit_amount=limit, currency="INR", enabled=True))
    db.flush()
    policies = {p.category: float(p.limit_amount) for p in db.scalars(select(PolicyRule).where(PolicyRule.enabled.is_(True)))}

    # Policy checks are independent from ML feature generation and model scores.
    for r in records:
        r.policy_violation = bool(r.amount is not None and float(r.amount) > policies.get(r.category, float("inf")))
    if len(valid) >= 8:
        features = _features(valid)
        scaled = StandardScaler().fit_transform(features)
        model = IsolationForest(n_estimators=160, contamination="auto", random_state=42, n_jobs=-1)
        model.fit(scaled)
        anomaly_values = -model.decision_function(scaled)
        ranks = pd.Series(anomaly_values).rank(method="average", pct=True).to_numpy()
        cluster_count = min(4, max(2, round(np.sqrt(len(valid) / 2))))
        cluster_model = KMeans(n_clusters=cluster_count, random_state=42, n_init=10)
        cluster_ids = cluster_model.fit_predict(scaled)
        for i, record in enumerate(valid):
            percentile = float(ranks[i])
            record.anomaly_score = round(percentile * 100, 2)
            record.risk = "high" if percentile >= 0.94 else "review" if percentile >= 0.78 else "normal"
            record.cluster_id = int(cluster_ids[i])
            record.model_name = "Isolation Forest"
            emp_claims = [float(x.amount) for x in valid if x.employee_id == record.employee_id]
            cat_claims = [float(x.amount) for x in valid if x.category == record.category]
            peer_claims = [float(x.amount) for x in valid if (x.department.name if x.department else "Unassigned") == (record.department.name if record.department else "Unassigned")]
            typical_emp = float(np.mean(emp_claims)) if emp_claims else 0
            typical_cat = float(np.mean(cat_claims)) if cat_claims else 0
            if typical_emp and float(record.amount) > typical_emp * 2.4:
                record.anomaly_reason = f"Amount is {float(record.amount) / typical_emp:.1f}× this employee's average"
            elif typical_cat and float(record.amount) > typical_cat * 2.2:
                record.anomaly_reason = f"Above typical {record.category.lower()} spending"
            elif record.risk != "normal":
                record.anomaly_reason = "Spending pattern differs from learned employee, category and department patterns"
            else:
                record.anomaly_reason = None
        # K-Means describes peer spending patterns; it does not independently mark fraud/anomalies.
    else:
        cluster_ids = []
        for r in valid:
            r.anomaly_score = 0
            r.risk = "normal"
            r.anomaly_reason = "Insufficient valid history for Isolation Forest (minimum 8 records)."
            r.cluster_id = None
            r.model_name = "Insufficient history"
    valid_ids = {r.id for r in valid}
    for r in records:
        if r.id not in valid_ids:
            r.anomaly_score = None
            r.risk = "normal"
            r.anomaly_reason = None
            r.model_name = None
            r.cluster_id = None

    duplicate_statuses = {(p.transaction_a_id, p.transaction_b_id): p.status
                          for p in db.scalars(select(DuplicateClaim).where(DuplicateClaim.dataset_id == dataset_id))}
    db.execute(delete(DuplicateClaim).where(DuplicateClaim.dataset_id == dataset_id))
    sorted_records = sorted(valid, key=lambda r: (r.employee_id, r.transaction_date, r.id))
    duplicate_count = 0
    for i, a in enumerate(sorted_records):
        for b in sorted_records[i + 1:]:
            if a.employee_id != b.employee_id:
                if b.employee_id > a.employee_id:
                    break
                continue
            if (b.transaction_date - a.transaction_date).days > 1:
                break
            days = abs((b.transaction_date - a.transaction_date).days)
            amount_match = abs(float(a.amount) - float(b.amount)) <= max(1.0, float(a.amount) * 0.01)
            fields = []
            if a.employee_id == b.employee_id: fields.append("employee_id")
            if a.transaction_date == b.transaction_date: fields.append("date")
            if float(a.amount) == float(b.amount): fields.append("amount")
            if a.category == b.category: fields.append("category")
            invoice_score = _similarity(a.invoice, b.invoice) if a.invoice and b.invoice else 0
            description_score = _similarity(a.description, b.description) if a.description and b.description else 0
            if invoice_score >= 0.8: fields.append("invoice")
            if description_score >= 0.88: fields.append("description")
            exact = (a.transaction_date == b.transaction_date and float(a.amount) == float(b.amount)
                     and a.category == b.category and (a.invoice or "") == (b.invoice or "")
                     and (a.description or "") == (b.description or "") and a.currency == b.currency
                     and (a.payment_method or "") == (b.payment_method or ""))
            potential = amount_match and days <= 1 and (a.category == b.category or invoice_score >= 0.8 or description_score >= 0.88)
            if exact or potential:
                db.add(DuplicateClaim(dataset_id=dataset_id, transaction_a_id=a.id, transaction_b_id=b.id,
                                      match_type="exact" if exact else "potential",
                                      match_score=100.0 if exact else round(max(70, 50 + 25 * max(invoice_score, description_score)), 2),
                                      matching_fields=fields, status=duplicate_statuses.get((a.id, b.id), "open")))
                duplicate_count += 1

    # Upsert alerts for model flags and keep human review decisions intact on reruns.
    existing = {a.transaction_id: a for a in db.scalars(select(Alert).where(Alert.dataset_id == dataset_id))}
    wanted = set()
    for r in valid:
        if r.risk == "normal":
            continue
        wanted.add(r.id)
        alert = existing.get(r.id)
        if alert is None:
            alert = Alert(dataset_id=dataset_id, transaction_id=r.id, priority="high" if r.risk == "high" else "medium",
                          reason=r.anomaly_reason or "Potential anomaly in expense pattern",
                          suggested_action="Review supporting receipt, business purpose and peer claims.")
            db.add(alert)
        else:
            alert.priority = "high" if r.risk == "high" else "medium"
            alert.reason = r.anomaly_reason or "Potential anomaly in expense pattern"
    for transaction_id, alert in existing.items():
        if transaction_id not in wanted and alert.status == "open":
            db.delete(alert)
    db.flush()
    exact_pairs = db.scalar(select(func.count()).select_from(DuplicateClaim).where(DuplicateClaim.dataset_id == dataset_id, DuplicateClaim.match_type == "exact")) or 0
    return {"analyzed": len(valid), "invalid": len(records) - len(valid), "anomalies": sum(r.risk != "normal" for r in valid),
            "high_priority": sum(r.risk == "high" for r in valid), "clusters": len(set(r.cluster_id for r in valid if r.cluster_id is not None)),
            "duplicate_pairs": duplicate_count, "exact_duplicate_pairs": exact_pairs, "potential_duplicate_pairs": duplicate_count - exact_pairs,
            "policy_violations": sum(r.policy_violation for r in records), "model": "Isolation Forest" if len(valid) >= 8 else "Insufficient history"}
