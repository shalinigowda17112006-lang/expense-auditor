# LedgerLens REST API

All paths are prefixed with `/api`. The OpenAPI UI at `/docs` is the canonical interactive reference and includes schemas, query parameters, and error responses. Dataset ID parameters are optional on active-dataset endpoints; when omitted, the newest dataset is used.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | API version and database connectivity |
| `GET` | `/bootstrap` | Active dataset metadata and saved policy rules |
| `POST` | `/uploads` | Multipart CSV/Excel upload, validation, persistence, and analysis |
| `POST` | `/datasets/demo` | Create and analyze the synthetic demo dataset |
| `POST` | `/datasets/{dataset_id}/analyze` | Re-run Isolation Forest, K-Means, duplicate and policy analysis |
| `GET` | `/transactions` | Search/filter/sort/page transactions (`q`, department, category, risk, dates, page, page_size, sort_by, order) |
| `GET` | `/transactions/{transaction_id}` | Full transaction, raw row, validation and analysis details |
| `GET` | `/dashboard` | Calculated metrics and chart series |
| `GET` | `/anomalies` | Transactions ranked as potential anomalies |
| `GET` | `/clusters` | K-Means group summaries for analyzed spending patterns |
| `GET` | `/duplicates` | Exact and potential claim pairs; filter by status |
| `PATCH` | `/duplicates/{duplicate_id}` | Set duplicate review to `open`, `confirmed`, or `dismissed` |
| `GET` | `/policies` | Category policy limits |
| `PUT` | `/policies` | Upsert policy limits and independently recalculate policy flags |
| `GET` | `/employees` | Employee totals, averages, categories, claim history, and flags |
| `GET` | `/employees/{employee_id}` | Employee profile with department peer average |
| `GET` | `/alerts` | Potential anomaly alerts, filterable by priority and status |
| `PATCH` | `/alerts/{alert_id}` | Save review status and note (`open`, `under_review`, `resolved`, `dismissed`) |
| `GET` | `/reports/{report_type}` | JSON or CSV report; types: `overall`, `department`, `category`, `anomalies`, `duplicates`, `employees`, `policies`; supports `date_from`, `date_to`, `format=csv` |
| `POST` | `/chat` | Ask LedgerLens AI about the active dataset; sends only allowlisted summaries and up to 10 stored transaction references to Groq |
| `DELETE` | `/workspace` | Delete all datasets, transactions, employees, departments, alerts, duplicate cases, and reviews |

### AI assistant

`POST /api/chat` accepts JSON: `{"message":"Show suspicious transactions","history":[{"role":"user","content":"..."},{"role":"model","content":"..."}],"dataset_id":1,"date_from":"2026-01-01","date_to":"2026-03-31"}`. `message` is required (1–2,000 chars), history is optional (at most 10 turns, each at most 2,000 chars), and date fields are optional. When both ISO dates appear in the question, they are used as the range. The response contains `answer`, `references` (transaction IDs and risk labels), and `structured_data` when a summary was retrieved. Empty-workspace and not-found transaction questions are answered from database state without calling Groq. Other questions require `AI_PROVIDER=groq`, `GROQ_API_KEY`, and `GROQ_MODEL`; missing or rejected keys and unavailable models return HTTP 503, rate limits return HTTP 503, timeouts return HTTP 504, and other provider/network errors return HTTP 502. Groq receives compact, allowlisted database fields, not raw imported rows, receipts, or SQL access. Chat history stays in the current browser session; the server does not persist messages.

The assistant uses the official [Groq Python SDK](https://github.com/groq/groq-python) and Groq Chat Completions API. The SDK calls `https://api.groq.com/openai/v1/chat/completions` and the model catalog at `https://api.groq.com/openai/v1/models`. Set `AI_PROVIDER=groq`, `GROQ_API_KEY`, and `GROQ_MODEL` in the project-root `.env`; the API key never goes in frontend files. Gemini environment variables are inactive and are not used by the provider selector.

Uploads require a recognizable amount column (`amount`, `transaction_amount`, `expense_amount`, `total`, or `value`). Other recognized columns and their aliases are described in `backend/app/ingest.py`. Invalid rows are represented in `validation_errors` and retained for audit.
