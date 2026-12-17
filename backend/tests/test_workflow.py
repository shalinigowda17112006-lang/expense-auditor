import io
import os
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from app.database import Base, get_db
from app.main import app


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection, _):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    def override_db():
        session = Session()
        try:
            yield session
        finally:
            session.close()
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def csv_file():
    lines = ["transaction_id,employee_id,employee_name,department,date,amount,currency,category,payment_method,description,invoice"]
    for i in range(12):
        employee = "E01" if i in (0, 1, 11) else f"E{i % 4 + 1:02}"
        department = "Engineering" if employee in ("E01", "E03") else "Sales"
        amount = 2500 if i < 11 else 75000
        category = "Food" if i < 11 else "Travel"
        date = "2026-02-01" if i in (0, 1) else f"2026-02-{(i % 20) + 2:02}"
        invoice = "INV-DUP" if i in (0, 1) else f"INV-{i}"
        description = "Team lunch" if i in (0, 1) else f"Business expense {i}"
        lines.append(f"TX{i:03},{employee},Employee {employee[-2:]},{department},{date},{amount},INR,{category},Card,{description},{invoice}")
    lines.append("BAD001,E99,Incomplete,Operations,not-a-date,not-money,INR,Other,Card,Needs correction,")
    return "\n".join(lines).encode()


def test_upload_analysis_policy_duplicates_reviews_reports(client):
    frontend = client.get("/")
    assert frontend.status_code == 200 and "Corporate Expense Anomaly Auditor" in frontend.text
    frontend_script = client.get("/app.js")
    assert frontend_script.status_code == 200 and "'/bootstrap'" in frontend_script.text and "localStorage" not in frontend_script.text
    upload = client.post("/api/uploads", files={"file": ("claims.csv", csv_file(), "text/csv")})
    assert upload.status_code == 200, upload.text
    body = upload.json()
    dataset_id = body["dataset"]["id"]
    assert body["dataset"]["row_count"] == 13
    assert body["data_quality"]["invalid_amounts"] == 1
    assert body["data_quality"]["invalid_dates"] == 1
    assert body["processing"]["model"] == "Isolation Forest"
    assert body["processing"]["clusters"] >= 2

    transactions = client.get(f"/api/transactions?dataset_id={dataset_id}&page_size=100").json()
    assert transactions["total"] == 13
    invalid = next(x for x in transactions["items"] if x["id"] == "BAD001")
    assert invalid["amount"] is None and invalid["validation_errors"]
    assert client.get(f"/api/transactions?dataset_id={dataset_id}&q=TX000&page_size=20").json()["total"] >= 1

    dashboard = client.get(f"/api/dashboard?dataset_id={dataset_id}").json()
    assert dashboard["total_transactions"] == 13
    assert dashboard["total_expenses"] > 0
    assert dashboard["policy_violations"] >= 1
    assert client.get(f"/api/anomalies?dataset_id={dataset_id}").status_code == 200
    assert client.get(f"/api/clusters?dataset_id={dataset_id}").json()["total"] >= 2

    duplicates = client.get(f"/api/duplicates?dataset_id={dataset_id}").json()["items"]
    assert any(x["match_type"] == "exact" for x in duplicates)
    pair = duplicates[0]
    assert client.patch(f"/api/duplicates/{pair['id']}", json={"status": "confirmed"}).json()["status"] == "confirmed"

    employees = client.get(f"/api/employees?dataset_id={dataset_id}").json()["items"]
    assert employees and employees[0]["transaction_count"] > 0
    assert client.get(f"/api/employees/{employees[0]['employee_id']}?dataset_id={dataset_id}").status_code == 200

    policies = client.get("/api/policies").json()["items"]
    travel = next(x for x in policies if x["category"] == "Travel")
    travel["limit_amount"] = 10000
    saved = client.put("/api/policies", json=[travel]).json()["items"]
    assert next(x for x in saved if x["category"] == "Travel")["limit_amount"] == 10000

    alerts = client.get(f"/api/alerts?dataset_id={dataset_id}").json()["items"]
    assert alerts
    reviewed = client.patch(f"/api/alerts/{alerts[0]['id']}", json={"status": "under_review", "note": "Receipt requested", "reviewer": "Auditor"})
    assert reviewed.status_code == 200
    assert reviewed.json()["note"] == "Receipt requested"
    assert client.get(f"/api/alerts?dataset_id={dataset_id}&status=under_review").json()["total"] == 1

    report = client.get(f"/api/reports/department?dataset_id={dataset_id}").json()
    assert report["items"]
    csv_report = client.get(f"/api/reports/anomalies?dataset_id={dataset_id}&format=csv")
    assert csv_report.status_code == 200 and "text/csv" in csv_report.headers["content-type"]
    assert client.post(f"/api/datasets/{dataset_id}/analyze").status_code == 200
    refreshed_pairs = client.get(f"/api/duplicates?dataset_id={dataset_id}").json()["items"]
    assert any(x["status"] == "confirmed" and x["match_type"] == "exact" for x in refreshed_pairs)


def test_synthetic_demo_health_and_validation(client):
    assert client.get("/api/health").json()["status"] == "ok"
    demo = client.post("/api/datasets/demo")
    assert demo.status_code == 200
    assert demo.json()["dataset"]["source"] == "synthetic_demo"
    assert demo.json()["processing"]["analyzed"] == 42
    assert client.get("/api/dashboard").status_code == 200
    invalid = client.post("/api/uploads", files={"file": ("bad.txt", b"amount\n3", "text/plain")})
    assert invalid.status_code == 415


def test_excel_upload_is_processed(client):
    import pandas as pd
    workbook = io.BytesIO()
    pd.DataFrame([{"Transaction ID": f"X{i}", "Employee ID": f"E{i%3}", "Department": "Ops",
                   "Date": f"2026-01-{i+1:02}", "Amount": i * 100 + 500, "Category": "Travel"} for i in range(9)]).to_excel(workbook, index=False)
    response = client.post("/api/uploads", files={"file": ("claims.xlsx", workbook.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert response.status_code == 200, response.text
    assert response.json()["processing"]["analyzed"] == 9
