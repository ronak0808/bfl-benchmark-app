# BFL Benchmark App

A standalone Django + Django REST Framework Orders & Inventory API intended to serve as an external application monitored by Backend Failure Lens (BFL) in a future milestone.

This repository is completely independent from `backend-failure-lens` (separate Git repository, virtual environment, settings, SQLite database, and port).

## Setup

Create and activate a Python 3.13 virtual environment, then install dependencies:

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Install the local `bfl-sdk` package in editable mode inside this virtual environment:

```bash
pip install -e ../bfl-sdk
```

Apply database migrations:

```bash
python manage.py migrate
```

Seed predictable benchmark data (idempotent):

```bash
python manage.py seed_benchmark
```

See [benchmark/BENCHMARK.md](benchmark/BENCHMARK.md) for the seed dataset and planned failure scenarios.

## Run Locally

Start the development server on port `8001` (avoiding BFL's default port `8000`):

```bash
python manage.py runserver 8001
```

To enable reporting to a running local BFL instance, copy `.env.example` to `.env`, set `BFL_API_KEY` from BFL's `create_project_key` command, load it into your shell, and start the server:

```bash
set -a && source .env && set +a
python manage.py runserver 8001
```

`.env` is Git-ignored and should never be committed. When `BFL_INGEST_URL` or `BFL_API_KEY` is unset (such as during normal `pytest` runs), `bfl-sdk` acts as a safe no-op.

## Run Tests

```bash
pytest -v
```

## API Endpoints

- `GET /api/products/` — list products
- `POST /api/products/` — create a product
- `GET /api/products/<int:pk>/` — retrieve a product
- `GET /api/orders/` — list orders (with customer, discount, and line items)
- `GET /api/orders/<int:pk>/` — retrieve an order detail

## Scope Status

- Normal application domain models and CRUD/read endpoints are implemented.
- Intentional benchmark bugs, reporting hooks, and BFL ingestion integration are **not** implemented yet.
