# LedgerLens — Corporate Expense Anomaly Auditor

LedgerLens is a local full-stack expense auditing starter. FastAPI serves the existing responsive HTML/CSS frontend and the REST API from one address. Python processes CSV and Excel files with Pandas/NumPy, detects unusual patterns with scikit-learn, and stores claims and auditor decisions in PostgreSQL.

This guide assumes Windows 10/11 and PowerShell. The easiest setup uses Docker Desktop to run PostgreSQL; Python and the application run directly in Windows.

## 1. Install the prerequisites

### Install Python 3.11

1. Open the [official Python for Windows downloads page](https://www.python.org/downloads/windows/).
2. Download a Python **3.11.x 64-bit Windows installer**. This project pins package versions tested with Python 3.11.
3. Run the installer. Select **Add python.exe to PATH** if the option appears, then finish installation.
4. Open a new PowerShell window and confirm the Python launcher can find it:

```powershell
py -3.11 --version
```

If PowerShell says `py` is not recognized, close and reopen PowerShell. If it still fails, rerun the Python installer and enable the Python Launcher, or use the official download page above.

### Install PostgreSQL with Docker Desktop (recommended)

1. Install [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/). The standard WSL 2 setup is suitable for most Windows computers; follow Docker’s installer prompts if WSL 2 must be enabled.
2. Start Docker Desktop and wait for it to report that the engine is running.
3. Open a **new** PowerShell and check both commands:

```powershell
docker --version
docker compose version
```

Docker Compose will start PostgreSQL from this project’s `docker-compose.yml`; you do not need to install PostgreSQL separately or use pgAdmin for this setup.

### Alternative: install PostgreSQL directly

If you do not want Docker, use the [official PostgreSQL Windows download page](https://www.postgresql.org/download/windows/) and its linked installer. During setup, remember the password you choose for the `postgres` database user and the port (normally `5432`). Create a database named `expense_auditor` using pgAdmin or SQL Shell (psql). Then edit `DATABASE_URL` in `.env` to use your PostgreSQL username and password, for example:

```text
DATABASE_URL=postgresql+psycopg://postgres:YOUR_PASSWORD@localhost:5432/expense_auditor
```

Replace `YOUR_PASSWORD`; do not include the angle brackets. Special characters in a password must be URL-encoded. Continue at **Install the project’s Python packages** below.

## 2. Open the project and install its Python packages

Open PowerShell and change to the project folder. This is the current workspace path; if you moved the folder, substitute its new path:

```powershell
Set-Location -LiteralPath 'C:\Users\P SHALINI\Downloads\expense auditor'
```

Create a private Python environment for this project, then install its pinned dependencies:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The environment is local to this project. The commands use its Python directly, so you do not need to activate it or change PowerShell execution policy.

## 3. Start and configure PostgreSQL

For the Docker setup, from the project folder run:

```powershell
docker compose up -d db
docker compose ps
```

Wait until the `db` service is `healthy`. If it is still starting, check its log and wait a few seconds:

```powershell
docker compose logs db
```

The local development database values are already in `docker-compose.yml`:

- Database: `expense_auditor`
- User: `expense`
- Password: `expense`
- Host port: `5432`

These are development-only credentials. Change them before using a shared or production server, and update the connection URL to match.

## 4. Configure environment variables and create the tables

Create your local `.env` file from the example:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

If `.env` already exists, keep it and edit the existing file instead of overwriting it.

The defaults in `.env.example` match the local Docker database. The app reads this file on startup. It contains:

| Variable | What it controls | Local value |
|---|---|---|
| `DATABASE_URL` | PostgreSQL connection address | `postgresql+psycopg://expense:expense@localhost:5432/expense_auditor` |
| `CORS_ORIGINS` | Browser origins allowed to call the API | `http://localhost:8000` |
| `AUTO_CREATE_SCHEMA` | Development-only automatic table creation | `false` |
| `AI_PROVIDER` | Chat provider selected by the backend | `groq` |
| `GROQ_API_KEY` | Private server-side Groq key | Set from Groq Console; keep secret |
| `GROQ_MODEL` | Chat model enabled for your Groq account | `openai/gpt-oss-20b` |

Apply the checked-in database migration:

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
```

This creates the `datasets`, `departments`, `employees`, `expense_transactions`, `policy_rules`, `duplicate_claims`, `alerts`, and `audit_reviews` tables. Run this migration command again after installing a future project version that includes a new migration.

## 5. Start the application (backend and frontend)

There is **one server** for both parts: FastAPI serves the API and the existing frontend. You do not need a separate frontend development server.

In PowerShell, from the project folder, run:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --reload
```

Keep that window open while using the app. Open these addresses in your browser:

- App: [http://localhost:8000](http://localhost:8000)
- Interactive API tester: [http://localhost:8000/docs](http://localhost:8000/docs)
- OpenAPI schema: [http://localhost:8000/openapi.json](http://localhost:8000/openapi.json)
- Database health: [http://localhost:8000/api/health](http://localhost:8000/api/health)

To stop the application, focus the PowerShell server window and press **Ctrl+C**. PostgreSQL keeps running. To stop PostgreSQL later:

```powershell
docker compose stop db
```

To start it again, use `docker compose start db`. Do not use `docker compose down -v` unless you intend to permanently erase the local database volume.

## 6. Try the app

1. Open the app URL above.
2. Choose **Explore demo**. The server creates a clearly marked synthetic dataset and runs the models on it.
3. Open **Expense transactions**, **Anomaly detection**, **Duplicate claims**, **Policy violations**, **Employee insights**, **Analytics & reports**, and **Alerts**. These pages load calculated records and saved decisions from the backend.
4. To use your own records, open **Upload dataset**, choose a CSV or Excel workbook, and review the returned data quality summary. Uploads create a new dataset; they do not delete earlier datasets.
5. Invalid records are kept in PostgreSQL with validation messages. They are excluded from model fitting until their amount and date are valid.

## 7. Test the API endpoints

The FastAPI interactive page at `/docs` is the easiest way to try endpoints: expand an endpoint, select **Try it out**, fill in its parameters/body, and select **Execute**. The following PowerShell commands are copyable alternatives. Run them in a **second** PowerShell window while the app is running.

### Check the app and load demo data

```powershell
Invoke-RestMethod http://localhost:8000/api/health
Invoke-RestMethod http://localhost:8000/api/bootstrap
$demo = Invoke-RestMethod -Method Post http://localhost:8000/api/datasets/demo
$datasetId = $demo.dataset.id
$demo.processing
```

### Read the dashboard, transactions, model findings and clusters

```powershell
Invoke-RestMethod "http://localhost:8000/api/dashboard?dataset_id=$datasetId"
Invoke-RestMethod "http://localhost:8000/api/transactions?dataset_id=$datasetId&page=1&page_size=10"
Invoke-RestMethod "http://localhost:8000/api/transactions?dataset_id=$datasetId&q=TXN001"
Invoke-RestMethod "http://localhost:8000/api/anomalies?dataset_id=$datasetId"
Invoke-RestMethod "http://localhost:8000/api/clusters?dataset_id=$datasetId"
Invoke-RestMethod "http://localhost:8000/api/transactions/TXN001?dataset_id=$datasetId"
```

Transaction filters include `q`, `department`, `category`, `risk`, `date_from`, `date_to`, `page`, and `page_size`. For sorting, pass `sort_by=date` or `sort_by=amount` and `order=asc` or `order=desc`.

### Read and update duplicate review

```powershell
$pairs = Invoke-RestMethod "http://localhost:8000/api/duplicates?dataset_id=$datasetId"
$pairs.items
```

To update a pair, replace `1` with an ID returned in the list:

```powershell
Invoke-RestMethod -Method Patch -Uri 'http://localhost:8000/api/duplicates/1' -ContentType 'application/json' -Body '{"status":"confirmed"}'
```

Allowed duplicate statuses are `open`, `confirmed`, and `dismissed`.

### Read and change policy limits

```powershell
Invoke-RestMethod http://localhost:8000/api/policies
$policyBody = @(@{ category = 'Travel'; limit_amount = 60000; currency = 'INR'; enabled = $true }) | ConvertTo-Json
Invoke-RestMethod -Method Put -Uri http://localhost:8000/api/policies -ContentType 'application/json' -Body $policyBody
```

Policy checks are recalculated independently of Isolation Forest scores.

### Read employee insights and alerts; save a review

```powershell
$employees = Invoke-RestMethod "http://localhost:8000/api/employees?dataset_id=$datasetId"
$employees.items
Invoke-RestMethod "http://localhost:8000/api/employees/E01?dataset_id=$datasetId"
$alerts = Invoke-RestMethod "http://localhost:8000/api/alerts?dataset_id=$datasetId"
$alerts.items
```

Save a review to the first alert returned:

```powershell
$alertId = $alerts.items[0].id
$reviewBody = @{ status = 'under_review'; note = 'Receipt requested'; reviewer = 'Auditor' } | ConvertTo-Json
Invoke-RestMethod -Method Patch -Uri "http://localhost:8000/api/alerts/$alertId" -ContentType 'application/json' -Body $reviewBody
```

Alert statuses are `open`, `under_review`, `resolved`, and `dismissed`.

### Download reports

```powershell
Invoke-RestMethod "http://localhost:8000/api/reports/department?dataset_id=$datasetId"
Invoke-WebRequest "http://localhost:8000/api/reports/anomalies?dataset_id=$datasetId&format=csv" -OutFile anomalies.csv
Invoke-WebRequest "http://localhost:8000/api/reports/overall?dataset_id=$datasetId&date_from=2026-01-01&format=csv" -OutFile summary.csv
```

Report types: `overall`, `department`, `category`, `anomalies`, `duplicates`, `employees`, and `policies`. The optional date filters are `date_from` and `date_to` in `YYYY-MM-DD` format.

### Upload a CSV or Excel file

Create a small CSV file for a safe local upload test:

```powershell
@'
transaction_id,employee_id,employee_name,department,date,amount,currency,category,description,invoice
T100,E100,Test Employee,Finance,2026-01-10,2400,INR,Food,Team lunch,R100
T101,E100,Test Employee,Finance,2026-01-12,3100,INR,Food,Project lunch,R101
'@ | Set-Content -Encoding utf8 .\sample-expenses.csv
```

Upload it with the Windows `curl.exe` command:

```powershell
curl.exe -F "file=@$PWD\sample-expenses.csv" http://localhost:8000/api/uploads
```

Excel `.xlsx` and `.xls` files can be uploaded the same way by replacing the path. Files are limited to 25 MB and 100,000 rows.

### Re-run analysis and clear test data

Use the dataset ID returned by upload/demo:

```powershell
Invoke-RestMethod -Method Post "http://localhost:8000/api/datasets/$datasetId/analyze"
```

`DELETE /api/workspace` is destructive: it permanently removes datasets, transactions, employees, departments, alerts, duplicate cases, and reviews. Use it only on data you are willing to erase:

```powershell
Invoke-RestMethod -Method Delete http://localhost:8000/api/workspace
```

## 8. Run the automated integration checks

From the project folder:

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
```

The tests use an isolated temporary SQLite database so they do not alter your PostgreSQL data. They cover frontend static delivery, CSV and Excel uploads, validation, model/clustering results, duplicate review, policy updates, employee reports, alert review, CSV reports, demo workflow, health checks, assistant widget wiring, chat validation, empty workspace, invalid transaction IDs, and Groq error handling. Run `/api/health` and a real chat request after configuring Groq and starting PostgreSQL.

## 9. Technologies and dependencies

- **Frontend:** existing HTML, CSS, and plain JavaScript; served by FastAPI from the same origin.
- **API/server:** Python 3.11, FastAPI, Uvicorn, Pydantic, python-multipart.
- **Data processing:** Pandas, NumPy, openpyxl (Excel `.xlsx`), xlrd (Excel `.xls`).
- **Machine learning:** scikit-learn Isolation Forest, StandardScaler, and K-Means.
- **AI assistant:** official Groq Python SDK (`groq`) and Groq Chat Completions API. The API key is server-side only.
- **Database:** PostgreSQL, SQLAlchemy ORM, Psycopg 3 driver, Alembic migrations.
- **Integration testing:** pytest and HTTPX/FastAPI TestClient.
- Exact pinned Python packages are listed in `requirements.txt`.

Isolation Forest is used when at least 8 claims have valid amounts and dates. It considers amount, employee/category/department-relative spending, claim frequency, calendar features, and encoded categories. Risk categories are relative model scores, not fraud probabilities. K-Means describes peer spending groups. Random Forest is shown as not trained because this project has no reliable labeled training data.

## 10. Common errors

| Error | What to try |
|---|---|
| `py` is not recognized | Install Python 3.11 from Python.org, enable the Python Launcher, then open a fresh PowerShell. |
| `docker` or `docker compose` is not recognized | Install and start Docker Desktop, then open a fresh PowerShell. |
| Docker says its engine is stopped | Start Docker Desktop and wait for its status to say it is running. |
| PostgreSQL connection refused / API health returns 503 | Run `docker compose ps`, then `docker compose logs db`; wait for the DB health check. Check that `.env` points to the correct host and port. |
| Port 5432 is already in use | Stop the other PostgreSQL service, or change the Compose mapping to `5433:5432` and change `.env` URL to use port `5433`. |
| Alembic cannot connect or says relation/table missing | Start PostgreSQL, verify `.env`, then rerun `.\.venv\Scripts\python.exe -m alembic upgrade head`. |
| `No module named ...` | From the project folder, run `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` again. |
| Port 8000 is already in use | Stop the other app or start Uvicorn with `--port 8001`; then open `http://localhost:8001`. |
| Upload says amount column is missing | Include an amount column named `amount`, `transaction_amount`, `expense_amount`, `total`, or `value`. |
| Excel upload reports an unreadable workbook | Make sure the file is a real `.xlsx`/`.xls` workbook and not a renamed CSV. |
| Dataset has no anomaly scores | Isolation Forest requires 8 valid records. Rows with invalid dates or amounts are kept but are not included in model fitting. |
| No duplicate matches appear | Duplicate detection only reports claims with sufficiently similar employee/date/amount/category/receipt/purpose fields; it intentionally does not label every repeated amount a duplicate. |
| PowerShell cannot activate the virtual environment | Activation is not required; run the explicit `\.venv\Scripts\python.exe` commands shown above. |
| Chat says `LedgerLens AI is not configured` | Set a real `GROQ_API_KEY` in project `.env`, set `AI_PROVIDER=groq`, and restart Uvicorn. Empty-workspace and unknown-transaction answers work without Groq. |
| Groq says a model cannot be found or used | Check `GROQ_MODEL` against `https://api.groq.com/openai/v1/models` for your API key. The app's current configured model was verified against the account. |
| Groq returns a rate limit | Wait briefly and retry, or review the account's rate limits in Groq Console. |
| Chat times out or cannot connect | Check internet access and retry; the Groq request has a bounded timeout. |

## Project structure

```text
expense auditor/
├── index.html
├── styles.css
├── app.js
├── requirements.txt
├── .env.example
├── docker-compose.yml
├── alembic.ini
├── API.md
├── README.md
└── backend/
    ├── app/
    │   ├── __init__.py
    │   ├── main.py
    │   ├── database.py
    │   ├── models.py
    │   ├── ingest.py
    │   ├── analysis.py
    │   ├── chat_service.py
    │   └── ai_provider.py
    ├── migrations/
    │   ├── env.py
    │   ├── script.py.mako
    │   └── versions/
    │       └── 0001_initial.py
    └── tests/
        ├── test_chat.py
        └── test_workflow.py
```
## API endpoint map

See [API.md](API.md) for endpoint purposes and parameters. FastAPI publishes the full schema and request/response examples at `/docs`.

## Security note

This starter does not implement authentication or organization-level authorization. Keep it local and trusted until those controls, HTTPS, secret management, upload scanning, and retention rules are configured. Do not use the sample database credentials in a shared or production deployment.

## LedgerLens AI Assistant

The floating **LedgerLens AI Assistant** button opens a chat panel on desktop and mobile. It answers from the active uploaded dataset and saved analysis results. The backend performs controlled database queries and sends compact summaries and relevant transaction evidence to Groq; it does not send raw imported rows, receipts, or API keys. The chatbot cannot change or approve an audit record. A flagged expense is a prompt for human review, not proof of fraud. Conversation history stays in the current browser session and can be cleared with the reset button.

### Configure Groq

1. Create or copy a key in [Groq Console](https://console.groq.com/keys).
2. In project-root `.env`, set `AI_PROVIDER=groq`, `GROQ_API_KEY=your-real-key`, and `GROQ_MODEL=openai/gpt-oss-20b`. Keep the key private; `.env` is excluded from Git. The previous Gemini settings may remain in `.env` but are inactive.
3. Install the project dependencies with `\.venv\Scripts\python.exe -m pip install -r requirements.txt`.
4. Restart the backend. The key stays on the server and is never sent to the browser.

Example chat call after a dataset is loaded:

```powershell
$chatBody = @{ message = 'Show suspicious transactions'; history = @() } | ConvertTo-Json -Depth 5
Invoke-RestMethod -Method Post -Uri 'http://localhost:8000/api/chat' -ContentType 'application/json' -Body $chatBody
```

More endpoint details are in [API.md](API.md); the live OpenAPI page at `/docs` lists the request schema and response fields. Questions about a missing transaction and questions with no active dataset get truthful local responses without Groq. Other questions require the key and an internet connection. Chat request data is sent to Groq; do not use this local prototype for sensitive personal data unless your organization has reviewed provider and privacy requirements. This starter still has no user authentication or multi-tenant data boundary.
