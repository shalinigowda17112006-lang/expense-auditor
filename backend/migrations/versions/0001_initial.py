"""Initial expense auditor schema."""
from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("departments", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("name", sa.String(160), nullable=False), sa.UniqueConstraint("name"))
    op.create_index("ix_departments_name", "departments", ["name"], unique=True)
    op.create_table("employees", sa.Column("employee_id", sa.String(160), primary_key=True), sa.Column("name", sa.String(240)), sa.Column("department_id", sa.Integer(), sa.ForeignKey("departments.id", ondelete="SET NULL")))
    op.create_index("ix_employees_department_id", "employees", ["department_id"])
    op.create_table("datasets", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("filename", sa.String(500), nullable=False), sa.Column("source", sa.String(40), nullable=False), sa.Column("row_count", sa.Integer(), nullable=False), sa.Column("columns", sa.JSON(), nullable=False), sa.Column("analysis_summary", sa.JSON()), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_datasets_created_at", "datasets", ["created_at"])
    op.create_table("expense_transactions", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("dataset_id", sa.Integer(), sa.ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False), sa.Column("transaction_id", sa.String(180), nullable=False), sa.Column("employee_id", sa.String(160), sa.ForeignKey("employees.employee_id"), nullable=False), sa.Column("department_id", sa.Integer(), sa.ForeignKey("departments.id", ondelete="SET NULL")), sa.Column("transaction_date", sa.Date()), sa.Column("amount", sa.Numeric(16, 2)), sa.Column("currency", sa.String(8), nullable=False), sa.Column("category", sa.String(160), nullable=False), sa.Column("payment_method", sa.String(120)), sa.Column("description", sa.Text()), sa.Column("invoice", sa.String(240)), sa.Column("raw_data", sa.JSON(), nullable=False), sa.Column("validation_errors", sa.JSON(), nullable=False), sa.Column("anomaly_score", sa.Float()), sa.Column("risk", sa.String(24), nullable=False), sa.Column("anomaly_reason", sa.Text()), sa.Column("cluster_id", sa.Integer()), sa.Column("model_name", sa.String(80)), sa.Column("policy_violation", sa.Boolean(), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.UniqueConstraint("dataset_id", "transaction_id", name="uq_dataset_transaction_id"))
    for col in ["dataset_id", "employee_id", "department_id", "category", "risk", "policy_violation", "invoice"]:
        op.create_index(f"ix_expense_transactions_{col}", "expense_transactions", [col])
    op.create_index("ix_tx_dataset_date", "expense_transactions", ["dataset_id", "transaction_date"])
    op.create_index("ix_tx_dataset_employee", "expense_transactions", ["dataset_id", "employee_id"])
    op.create_table("policy_rules", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("category", sa.String(160), nullable=False), sa.Column("limit_amount", sa.Numeric(16, 2), nullable=False), sa.Column("currency", sa.String(8), nullable=False), sa.Column("enabled", sa.Boolean(), nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_policy_rules_category", "policy_rules", ["category"], unique=True)
    op.create_table("duplicate_claims", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("dataset_id", sa.Integer(), sa.ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False), sa.Column("transaction_a_id", sa.Integer(), sa.ForeignKey("expense_transactions.id", ondelete="CASCADE"), nullable=False), sa.Column("transaction_b_id", sa.Integer(), sa.ForeignKey("expense_transactions.id", ondelete="CASCADE"), nullable=False), sa.Column("match_type", sa.String(24), nullable=False), sa.Column("match_score", sa.Float(), nullable=False), sa.Column("matching_fields", sa.JSON(), nullable=False), sa.Column("status", sa.String(24), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.UniqueConstraint("transaction_a_id", "transaction_b_id", name="uq_duplicate_pair"))
    op.create_index("ix_duplicate_claims_dataset_id", "duplicate_claims", ["dataset_id"])
    op.create_table("alerts", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("dataset_id", sa.Integer(), sa.ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False), sa.Column("transaction_id", sa.Integer(), sa.ForeignKey("expense_transactions.id", ondelete="CASCADE"), nullable=False), sa.Column("priority", sa.String(24), nullable=False), sa.Column("reason", sa.Text(), nullable=False), sa.Column("suggested_action", sa.Text(), nullable=False), sa.Column("status", sa.String(24), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False), sa.UniqueConstraint("transaction_id", name="uq_alert_transaction"))
    for col in ["dataset_id", "transaction_id", "priority", "status"]:
        op.create_index(f"ix_alerts_{col}", "alerts", [col])
    op.create_table("audit_reviews", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("transaction_id", sa.Integer(), sa.ForeignKey("expense_transactions.id", ondelete="CASCADE"), nullable=False), sa.Column("status", sa.String(24), nullable=False), sa.Column("note", sa.Text()), sa.Column("reviewer", sa.String(240)), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False), sa.UniqueConstraint("transaction_id", name="uq_review_transaction"))
    op.create_index("ix_audit_reviews_transaction_id", "audit_reviews", ["transaction_id"])

def downgrade():
    for table in ["audit_reviews", "alerts", "duplicate_claims", "policy_rules", "expense_transactions", "datasets", "employees", "departments"]:
        op.drop_table(table)
