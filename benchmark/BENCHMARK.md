# BFL Benchmark Specification

> **Status:** Seed data (`seed_benchmark`), benchmark ground-truth documentation, and all 10 intentional benchmark failure scenarios (**`BUG-01` through `BUG-10`**) are **implemented** in `shop_api`. BFL integration, reporting hooks, SDK, and AI features remain **out of scope / not implemented**.

## Purpose and Scope

`bfl-benchmark-app` is an independent Django + Django REST Framework application used to evaluate **Backend Failure Lens (BFL)** in a controlled, repeatable way.

Its goals are to:
- Provide realistic orders-and-inventory domain models and working API endpoints.
- Seed predictable normal and edge-case database records without violating model constraints.
- Define a small catalog of 10 implemented, reproducible backend failure scenarios (`BUG-01`–`BUG-10`) plus 3 negative controls (`CTRL-01`–`CTRL-03`).
- Maintain written ground truth so future BFL incident capture, redaction, AI investigation, and regression-test draft generation can be evaluated objectively.

Out of scope for this milestone:
- Sending telemetry or connecting to BFL's database/API.
- Adding Gemini/AI dependencies or multi-tenancy/auth complexity.

## Application Architecture & Current Endpoints

- **Project:** `shop_config` (local SQLite `db.sqlite3`, port `8001`, Python 3.13, independent `.venv`).
- **App:** `shop_api` with models `Customer`, `Product`, `Discount`, `Order`, and `OrderItem`.
- **Currently implemented working endpoints:**
  - `GET /api/products/` — list products
  - `POST /api/products/` — create a product
  - `GET /api/products/<int:pk>/` — retrieve a product
  - `GET /api/orders/` — list orders (summary with `customer_name`, `discount_code`, `item_count`, `total`)
  - `GET /api/orders/<int:pk>/` — retrieve full order detail (nested `customer`, `discount`, `items`, `metadata`, `subtotal`, `discount_amount`, `total`)
- **Implemented benchmark bug endpoints:**
  - `GET /api/orders/<int:pk>/unit-average/` — `BUG-01` (intentional `ZeroDivisionError` when order has zero items)
  - `POST /api/orders/<int:pk>/shipping-label/` — `BUG-02` (intentional `KeyError` when `metadata.address.postal_code` is missing)
  - `GET /api/orders/<int:pk>/discount-summary/` — `BUG-03` (intentional `AttributeError` when `order.discount` is `None`)
  - `GET /api/products/?max_price=abc` — `BUG-04` (intentional `ValueError` from unvalidated `float()`)
  - `GET /api/orders/<int:pk>/primary-item/` — `BUG-05` (intentional `IndexError` when order has zero items)
  - `POST /api/orders/<int:pk>/total/` — `BUG-06` (intentional `TypeError` adding JSON `float` to `Decimal` subtotal)
  - `GET /api/products/<int:pk>/stock/` — `BUG-07` (intentional unhandled `Product.DoesNotExist` on missing PK)
  - `GET /api/discounts/active/` — `BUG-08` (intentional `Discount.MultipleObjectsReturned` with multiple active discounts)
  - `POST /api/products/bulk-register/` — `BUG-09` (intentional `IntegrityError` inside `transaction.atomic()` on duplicate SKU)
  - `POST /api/orders/<int:pk>/charge/` — `BUG-10` (intentional DRF `PaymentGatewayUnavailable` `503` containing synthetic fake secret)

## Seed Data & Reset Procedure

Run the idempotent seed command from the repository root:

```bash
python manage.py seed_benchmark
```

Running `seed_benchmark` repeatedly reconciles records by stable identifiers (`Customer.email`, `Product.sku`, `Discount.code`, `Order.metadata.seed_key`, and `(OrderItem.order, OrderItem.product)`) inside a single database transaction without creating duplicates.

- Obsolete `OrderItem` rows on a seeded order that are no longer in the seed definition are deleted so seeded items match the specification exactly.
- `OrderItem` enforces a database `UniqueConstraint` on `(order, product)`. If duplicate `Order` rows share the same `metadata.seed_key` or duplicate `OrderItem` rows somehow exist for the same `(order, product)` (e.g., on an unmigrated database), `seed_benchmark` fails fast with a `CommandError` and rolls back the transaction rather than silently discarding rows or picking `.first()`.

### Seeded Records

- **Customers (2):**
  - `ada@example.com` — `Ada Lovelace`
  - `grace@example.com` — `Grace Hopper`
- **Products (4):**
  - `SKU-KB-100` — `Mechanical Keyboard`, `$120.00`, stock `15`
  - `SKU-HUB-200` — `USB-C Hub`, `$49.99`, stock `40`
  - `SKU-MSE-300` — `Ergonomic Mouse`, `$79.50`, stock `0` (valid out-of-stock edge case)
  - `SKU-MNT-400` — `27-inch Monitor`, `$349.00`, stock `8`
- **Discounts (3):**
  - `WELCOME10` — `10.00%`, `is_active=True`
  - `HOLIDAY15` — `15.00%`, `is_active=True` (second active discount enabling `BUG-08` without violating `Discount.code` uniqueness)
  - `EXPIRED20` — `20.00%`, `is_active=False`
- **Orders (3):**
  - `order-normal-discounted` (`ada@example.com`, `WELCOME10`, `paid`, shipping `8.50`, includes `metadata.address.postal_code`) — items: `2 × SKU-KB-100`, `1 × SKU-HUB-200`.
  - `order-empty-no-discount` (`grace@example.com`, `discount=None`, `pending`, shipping `0.00`, no `metadata.address`) — **0 items** (valid empty order supporting `BUG-01`, `BUG-02`, `BUG-03`, and `BUG-05`).
  - `order-standard-no-discount` (`grace@example.com`, `discount=None`, `paid`, shipping `12.00`, no `metadata.address`) — item: `1 × SKU-MNT-400` (supports `BUG-06` and `BUG-10`).

### Resetting to a Clean Database

```bash
rm -f db.sqlite3
python manage.py migrate
python manage.py seed_benchmark
```

## Benchmark Failure Scenarios (`benchmark/cases.json`)

All 10 scenarios below are **implemented** and intentionally preserve every existing database and validator constraint.

| ID | Status | Exception / Status | Method & Route | Capture Path | Required Seed Record | Fake Secret |
| --- | --- | --- | --- | --- | --- | --- |
| `BUG-01` | Implemented | `ZeroDivisionError` (`500`) | `GET /api/orders/<empty_order_id>/unit-average/` | Middleware | `order-empty-no-discount` | No |
| `BUG-02` | Implemented | `KeyError` (`500`) | `POST /api/orders/<empty_order_id>/shipping-label/` | Middleware | `order-empty-no-discount` | No |
| `BUG-03` | Implemented | `AttributeError` (`500`) | `GET /api/orders/<empty_order_id>/discount-summary/` | Middleware | `order-empty-no-discount` | No |
| `BUG-04` | Implemented | `ValueError` (`500`) | `GET /api/products/?max_price=abc` | Middleware | Any (no specific row needed) | No |
| `BUG-05` | Implemented | `IndexError` (`500`) | `GET /api/orders/<empty_order_id>/primary-item/` | Middleware | `order-empty-no-discount` | No |
| `BUG-06` | Implemented | `TypeError` (`500`) | `POST /api/orders/<standard_order_id>/total/` | Middleware | `order-standard-no-discount` | No |
| `BUG-07` | Implemented | `Product.DoesNotExist` (`500`) | `GET /api/products/999999/stock/` | Middleware | Nonexistent product ID `999999` | No |
| `BUG-08` | Implemented | `Discount.MultipleObjectsReturned` (`500`) | `GET /api/discounts/active/` | Middleware | `WELCOME10` & `HOLIDAY15` (both active) | No |
| `BUG-09` | Implemented | `IntegrityError` (`500`) | `POST /api/products/bulk-register/` | Middleware | `SKU-KB-100` (already exists) | No |
| `BUG-10` | Implemented | `APIException` (`503`) | `POST /api/orders/<standard_order_id>/charge/` | DRF `5xx` handler | `order-standard-no-discount` | Yes (synthetic) |

### Reproducing Implemented Bugs

- **`BUG-01` (`ZeroDivisionError`):**
  1. Run `python manage.py seed_benchmark`.
  2. Start the server with `python manage.py runserver 8001`.
  3. Find the seeded empty order ID (`metadata.seed_key = "order-empty-no-discount"`, e.g. via `GET /api/orders/` where `item_count` is `0`).
  4. Request `GET http://127.0.0.1:8001/api/orders/<empty_order_id>/unit-average/`.
  5. Observe HTTP `500` caused by `ZeroDivisionError` (`float(subtotal) / total_quantity` with `total_quantity == 0`).
  6. Sanity check: requesting the same endpoint for `order-normal-discounted` (`2 × 120.00 + 1 × 49.99`, quantity `3`) returns HTTP `200` with `{"order_id": <id>, "unit_average": "96.66"}`.
- **`BUG-02` (`KeyError`):**
  1. Run `python manage.py seed_benchmark`.
  2. Start the server with `python manage.py runserver 8001`.
  3. Find the seeded empty order ID (`metadata.seed_key = "order-empty-no-discount"`, lacking `metadata.address`).
  4. Send `POST http://127.0.0.1:8001/api/orders/<empty_order_id>/shipping-label/` with body `{}`.
  5. Observe HTTP `500` caused by `KeyError: 'address'` when `OrderShippingLabelView.post()` accesses `order.metadata['address']['postal_code']`.
  6. Sanity check: posting to the same endpoint for `order-normal-discounted` returns HTTP `200` with `{"order_id": <id>, "recipient": "Ada Lovelace", "city": "London", "postal_code": "SW1A 1AA"}`.
- **`BUG-03` (`AttributeError`):**
  1. Run `python manage.py seed_benchmark` and start the server on port `8001`.
  2. Request `GET http://127.0.0.1:8001/api/orders/<empty_order_id>/discount-summary/` (`order-empty-no-discount`, `discount=None`).
  3. Observe HTTP `500` caused by `AttributeError` when `OrderDiscountSummaryView.get()` accesses `order.discount.percent_off`.
  4. Sanity check: requesting `order-normal-discounted` (`WELCOME10`, active, subtotal `289.99`) returns HTTP `200` with `{"discount_code": "WELCOME10", "percent_off": "10.00", "is_active": true, "discount_amount": "29.00"}`.
- **`BUG-04` (`ValueError`):**
  1. Start the server on port `8001`.
  2. Request `GET http://127.0.0.1:8001/api/products/?max_price=abc`.
  3. Observe HTTP `500` caused by `ValueError` from `float(max_price)` in `ProductListCreateView.get_queryset()`.
  4. Sanity check: `GET /api/products/?max_price=100` returns HTTP `200` with only products priced at or below `100.00`.
- **`BUG-05` (`IndexError`):**
  1. Run `python manage.py seed_benchmark` and start the server on port `8001`.
  2. Request `GET http://127.0.0.1:8001/api/orders/<empty_order_id>/primary-item/` (`order-empty-no-discount`, zero items).
  3. Observe HTTP `500` caused by `IndexError` when `OrderPrimaryItemView.get()` evaluates `list(order.items.all())[0]`.
  4. Sanity check: requesting `order-normal-discounted` returns HTTP `200` with `{"order_id": <id>, "primary_item": {...}}` (`SKU-KB-100`).
- **`BUG-06` (`TypeError`):**
  1. Run `python manage.py seed_benchmark` and start the server on port `8001`.
  2. Send `POST http://127.0.0.1:8001/api/orders/<standard_order_id>/total/` with JSON body `{"expedited_fee": 9.99}`.
  3. Observe HTTP `500` caused by `TypeError` when `OrderTotalView.post()` adds the JSON `float` directly to the `Decimal` subtotal.
  4. Sanity check: sending `{}` or `{"expedited_fee": 10}` returns HTTP `200` with `{"order_id": <id>, "subtotal": "349.00", "expedited_fee": "10.00", "total": "359.00"}`.
- **`BUG-07` (`Product.DoesNotExist`):**
  1. Start the server on port `8001`.
  2. Request `GET http://127.0.0.1:8001/api/products/999999/stock/`.
  3. Observe HTTP `500` caused by unhandled `Product.DoesNotExist` from `Product.objects.get(pk=pk)` in `ProductStockView.get()`.
  4. Sanity check: requesting an existing product ID (e.g., `SKU-KB-100`) returns HTTP `200` with `{"product_id": <id>, "sku": "SKU-KB-100", "stock_quantity": 15}`.
- **`BUG-08` (`Discount.MultipleObjectsReturned`):**
  1. Run `python manage.py seed_benchmark` (seeds both `WELCOME10` and `HOLIDAY15` as active) and start the server on port `8001`.
  2. Request `GET http://127.0.0.1:8001/api/discounts/active/`.
  3. Observe HTTP `500` caused by `Discount.MultipleObjectsReturned` from `Discount.objects.get(is_active=True)` in `ActiveDiscountView.get()`.
  4. Expected fixed behavior: return HTTP `200` with a JSON list of all active discounts via `Discount.objects.filter(is_active=True)` (serialized with `DiscountSerializer(..., many=True)`).
- **`BUG-09` (`IntegrityError` with atomic rollback):**
  1. Run `python manage.py seed_benchmark` (`SKU-KB-100` exists, `SKU-NEW-900` does not).
  2. Send `POST http://127.0.0.1:8001/api/products/bulk-register/` with the two-item batch from `benchmark/cases.json` (`SKU-NEW-900` followed by duplicate `SKU-KB-100`).
  3. Observe HTTP `500` caused by `IntegrityError` in `ProductBulkRegisterView.post()`; `transaction.atomic()` rolls back `SKU-NEW-900` and preserves existing products unchanged.
  4. Sanity check: posting two unique new SKUs returns HTTP `201` and inserts both rows.
- **`BUG-10` (`PaymentGatewayUnavailable` `503` with synthetic secret):**
  1. Run `python manage.py seed_benchmark`.
  2. Send `POST http://127.0.0.1:8001/api/orders/<standard_order_id>/charge/` with JSON body `{"simulate_outage": true}`.
  3. Observe HTTP `503` from DRF's exception handler with detail containing synthetic fake key `api_key=sk_test_fake_0000_not_real` (no real credentials or external payment calls).
  4. Sanity check: posting `{}` or `{"simulate_outage": false}` returns HTTP `200` with `{"order_id": <id>, "status": "charged"}`.

### Negative Controls (Must Not Be Captured as Server Failures)

- `CTRL-01` — `GET /api/products/` (`200 OK`)
- `CTRL-02` — `POST /api/products/` with negative `unit_price` (`400 Bad Request`)
- `CTRL-03` — `GET /api/products/999999/` (`404 Not Found`)

### Expected Fixed Behavior Clarifications

- **`BUG-01` (Empty-order unit average):** Returns HTTP `200 OK` with `{"order_id": <id>, "unit_average": null}` because the average unit price is undefined when an order has zero items (`total_quantity == 0`).
- **`BUG-03` (Discount summary):** The planned defect specifically targets dereferencing a missing (`None`) discount (`order.discount.percent_off`). Expected fixed behavior returns HTTP `200 OK` with consistent fields (`discount_code`, `percent_off`, `is_active`, `discount_amount`) for all three discount states:
  - **Missing (`discount=None`):** `discount_code: null`, `percent_off: "0.00"`, `is_active: false`, `discount_amount: "0.00"`.
  - **Inactive (`is_active=False`):** `discount_code: "<code>"`, `percent_off: "<percent_off>"`, `is_active: false`, `discount_amount: "0.00"` (not applied).
  - **Active (`is_active=True`):** `discount_code: "<code>"`, `percent_off: "<percent_off>"`, `is_active: true`, `discount_amount: "<computed>"`.
- **`BUG-05` (Empty-order primary item):** Uses `order.items.first()` and returns HTTP `200 OK` with `{"order_id": <id>, "primary_item": null}` when the order has no items.
- **`BUG-06` (`Decimal` + `float` mismatch):** The faulty implementation reads the JSON numeric `expedited_fee` value directly as a Python `float` (e.g., `9.99`) and adds it to a `Decimal` subtotal, raising `TypeError`. Expected fixed behavior validates `expedited_fee` with DRF `DecimalField` before adding.
- **`BUG-09` (Bulk-register uniqueness & rollback):** The reproduction payload submits a two-item batch: one valid new product (`SKU-NEW-900`) followed by the existing duplicate SKU (`SKU-KB-100`). The faulty implementation wraps direct `Product.objects.create(...)` calls (bypassing serializer validation) inside `transaction.atomic()`. Inserting `SKU-KB-100` raises `django.db.utils.IntegrityError` from the database unique constraint and rolls back the entire batch—including `SKU-NEW-900`—so no partial rows persist. Integration tests exercising this path must use `@pytest.mark.django_db(transaction=True)` to verify `SKU-NEW-900` was rolled back. Expected fixed behavior validates the full batch with `ProductSerializer(many=True)` inside `transaction.atomic()` and returns HTTP `400` without partial inserts.

### Constraint Adjustments from Initial Proposal

Two proposed cases were adjusted so no legitimate model constraint is weakened:
1. **`BUG-01` (`ZeroDivisionError`):** `OrderItem.quantity` enforces `MinValueValidator(1)`, so `quantity=0` is invalid. The scenario instead uses a valid empty `Order` (`order-empty-no-discount`, zero items, total quantity `0`).
2. **`BUG-08` (`MultipleObjectsReturned`):** `Discount.code` enforces `unique=True`, so duplicate discount codes cannot exist. The scenario instead models a common real-world bug: calling `Discount.objects.get(is_active=True)` when two legitimately distinct active discounts (`WELCOME10`, `HOLIDAY15`) exist.

`BUG-09` (`IntegrityError`) keeps `Product.sku` `unique=True` intact; the implemented bug triggers when an import path inserts directly via the ORM without running serializer validation.

## Separating Ground Truth from Observable Evidence

- `benchmark/BENCHMARK.md` and `benchmark/cases.json` live **only** inside `bfl-benchmark-app` as the evaluation rubric.
- When future BFL ingestion is wired up, **only runtime observable evidence** (HTTP method, route template, exception class, sanitized exception message, and frame-only stack trace) may be sent to BFL.
- Ground-truth fields (`ground_truth_root_cause`, `expected_fix`, `evidence_required`, `reproduction_request`) must **never** be attached to telemetry payloads or sent to Gemini.
- `BUG-10` uses a clearly fake credential string (e.g., `api_key=sk_test_fake_0000_not_real`) solely to verify redaction; no real API keys or secrets may ever appear in benchmark data.
