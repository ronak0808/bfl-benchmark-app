# BFL Benchmark App

A standalone Django + Django REST Framework Orders & Inventory API built to validate **Backend Failure Lens (BFL)** end to end. It is an independent repository with its own virtual environment, SQLite database, settings, and port (`8001`).

For concise Milestone 19–20 validation results, see [docs/BENCHMARK_RESULTS.md](docs/BENCHMARK_RESULTS.md). For the 10 seeded failure scenarios and seed dataset, see [benchmark/BENCHMARK.md](benchmark/BENCHMARK.md).

## What Backend Failure Lens Does

Backend Failure Lens captures sanitized backend error evidence from running Django/DRF applications, groups incidents by project for investigation, and helps developers turn confirmed incidents into repeatable local `pytest` regression tests.

## Architecture

The workflow is split into **three separate components**:

1. **BFL Server (`backend-failure-lens`)** — Central incident API, dashboard, AI-assisted investigation, and append-only regression verification history.
2. **BFL Python SDK (`bfl-sdk`)** — Lightweight, zero-dependency package installed in the host app. Captures unhandled Django exceptions (`BFLCaptureMiddleware`), handled DRF `5xx` errors (`bfl_exception_handler`), or explicit `report()` calls, and provides project-scoped API helpers to fetch minimal incident metadata and submit verification summaries.
3. **Local Regression-Test Tooling (currently inside this repo under `regression_contracts/` and `shop_api/management/commands/`)** — Runs strictly on the developer's machine. Inspects local code statically, builds reviewable draft recipes, stores approved JSON recipes (`.bfl/approved_contracts.json`), generates validated `pytest` tests, and classifies local `pytest` JUnit XML results.

> **Important:** The static analyzer, draft builder, recipe approval workflow, generator, and verifier are **not** currently bundled or installed through `bfl-sdk`. In Milestone 20 Stage 3 they were decoupled from `shop_api` via `WorkflowConfig` so they can be reused with other Django projects, while still residing in this repository.

## How Incidents Move from App to BFL

1. A failure occurs inside the Django/DRF app.
2. `bfl-sdk` extracts only sanitized metadata (`method`, resolved route template, `request_id`, `exception_type`, `exception_message`, and normalized `stack_trace`). Request bodies, query parameters, cookies, headers, and uploaded file bytes are not collected.
3. The SDK sends the payload over HTTP (`X-BFL-API-Key`) to BFL's `POST /api/ingest/incidents/`.
4. BFL validates, sanitizes, and stores the incident under the project tied to that API key.

When `BFL_INGEST_URL` or `BFL_API_KEY` is unset (such as during normal `pytest` runs), `bfl-sdk` acts as a safe no-op.

## How Local Analysis, Approval, Generation & Verification Work

1. **Analyze (`analyze_bfl_app`)** — Read-only static inspection of routes, views, models, DRF config, and existing tests.
2. **Draft (`draft_bfl_test`)** — Combines minimal incident metadata with analyzer output, separating discovered facts from items needing developer decisions (`needs_decision`).
3. **Review & Approve (`review_bfl_test`)** — Validates explicit developer decisions and saves declarative JSON recipes to `.bfl/approved_contracts.json` (no executable code stored in JSON).
4. **Generate (`generate_bfl_test`)** — Emits deterministic, AST-validated `pytest` files for either `reproduce` (pre-fix) or `regression` (post-fix) mode. Supports optional `requires_db` (non-ORM tests need no `@pytest.mark.django_db` or `pytest-django`) and constrained synthetic PNG `multipart_upload` specs.
5. **Verify (`bfl_verify_incident`)** — Fetches minimal incident metadata from BFL, generates and runs `pytest` locally using structured JUnit XML parsing, and optionally posts only a small verification summary back to BFL (never app source, fixtures, or test code).

Core reusable modules (`models.py`, `runtime.py`, `approved_store.py`, `review_workflow.py`, `generator.py`, `analyzer.py`, `draft_builder.py`) contain zero `shop_api` imports; benchmark-specific fixtures, rollback assertions, allowlisted model exceptions, and fixture error markers are injected via `BENCHMARK_WORKFLOW_CONFIG` in `regression_contracts/fixtures.py`.

## Setup

Create and activate a Python 3.13 virtual environment, install dependencies, and install the local SDK in editable mode:

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e ../bfl-sdk
```

Apply migrations and seed predictable benchmark data (idempotent):

```bash
python manage.py migrate
python manage.py seed_benchmark
```

## Run Locally

Start on port `8001` (avoiding BFL's default port `8000`):

```bash
python manage.py runserver 8001
```

To report failures to a running local BFL instance, copy `.env.example` to `.env`, set `BFL_INGEST_URL` (full `/api/ingest/incidents/` URL) and `BFL_API_KEY` (from BFL's `create_project_key` command), load them, and run the server:

```bash
set -a && source .env && set +a
python manage.py runserver 8001
```

`.env` is Git-ignored and must never be committed.

## Run Tests & Checks

```bash
pytest -q
python manage.py check
python manage.py makemigrations --check --dry-run
```

## Key API Endpoints

- Normal endpoints: `GET/POST /api/products/`, `GET /api/products/<int:pk>/`, `GET /api/orders/`, `GET /api/orders/<int:pk>/`
- Intentional benchmark endpoints (`BUG-01`–`BUG-10`): documented in [benchmark/BENCHMARK.md](benchmark/BENCHMARK.md)

## Current Limitations

- The local analyzer, draft builder, recipe store, generator, and verifier still live inside this repository and are not yet packaged as a standalone CLI or bundled with `bfl-sdk`.
- Static discovery does not yet inspect method-local serializers, `parser_classes`, broad `try/except` blocks, tests outside Django's `BASE_DIR`, or external service mocking boundaries.
- Some recipe details (such as expected status codes, response payloads, multipart upload specs, and overriding `response_mode` during approval) still require explicit developer decisions.
- Multipart upload generation currently supports only a single synthetic solid-white PNG field.
