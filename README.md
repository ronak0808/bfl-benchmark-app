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
