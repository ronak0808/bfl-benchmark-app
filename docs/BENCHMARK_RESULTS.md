# Benchmark & Independent Validation Results

A short record of what has been verified for **Backend Failure Lens (BFL)** across Milestones 19 and 20.

## A. Controlled Benchmark (`bfl-benchmark-app`)

**Scope:** 10 intentionally seeded backend bugs (`BUG-01` through `BUG-10`) covering common Django/DRF failure types: `ZeroDivisionError`, `KeyError`, `AttributeError`, `ValueError` (query parameter), `IndexError`, `TypeError` (Decimal/float), `Product.DoesNotExist`, `MultipleObjectsReturned`, `IntegrityError` (transaction rollback), and a DRF `503` `APIException` leaking a fake credential string.

- **Approved recipes:** 10 / 10 stored in [`.bfl/approved_contracts.json`](../.bfl/approved_contracts.json).
- **Three-way verification:** **30 / 30 phases passed** in isolated temporary copies (removed after each run; original source and database unchanged):
  - **Reproduction (buggy app):** Confirms the generated `reproduce` test catches the exact original failure (not an unrelated crash or import error).
  - **Fixed (patched app):** Confirms the generated `regression` test passes once the bug is fixed.
  - **Reintroduced (bug restored):** Confirms the **exact same** `regression` test file (matching SHA-256 hash) fails again when the bug returns, with structured JUnit XML confirming the expected failure mode.
- **Automated test suite results:**
  - End of Milestone 19 (pre-decoupling baseline): **119 passed**.
  - End of Milestone 20 Stage 3 (after decoupling `regression_contracts` from `shop_api` and adding optional `requires_db`, synthetic PNG `multipart_upload`, explicit `PIL.Image.DecompressionBombError` import allowlist, and portability tests): **126 passed**.
  - End of Milestones 21–22 (after extracting reusable tooling into the standalone `bfl-local` `0.1.0` wheel and migrating `bfl-benchmark-app` to consume it): **6 passed** standalone (`bfl-local`), **126 passed** benchmark (`bfl-benchmark-app`), and **30 / 30** three-way phases re-verified with identical `fixed`/`reintroduced` SHA-256 hashes.

## B. Independent Application Validation (`Ledger AI`)

To test whether the workflow generalizes beyond the benchmark app, BFL was validated against a separate personal Django project (**Ledger AI**: Python `3.15.2`, Django `6.1.4`, DRF `3.18.3`, no ORM models, multipart image upload, external Gemini API). All experiments ran against disposable copies (removed after verification).

- **SDK capture (Stage 1 — verified by execution):**
  - Both an escaping `ValueError` (captured automatically by `BFLCaptureMiddleware`) and a caught HTTP `502` `RuntimeError` (reported explicitly via `get_django_client().report()`) reached BFL under a dedicated project (`ledger-ai`) with no duplicates, no live Gemini calls, and zero leaked image bytes, query parameters, headers, cookies, or secret sentinels.
- **Regression-test generation (Stage 4 — verified by execution):**
  - First tested a suspected `PIL.Image.DecompressionBombError` bug through the real API and found it did **not** reproduce because Django's `ImageField.to_python()` converts it to HTTP `400` (`invalid_image`) before `validate_image()` runs.
  - Selected a genuine, reproducible bug in Ledger AI instead: when `GEMINI_API_KEY` is unset, `services/ledger_extraction.py` raises `ValueError("GEMINI_API_KEY is missing from .env")`, which the view catches and returns as HTTP `422`, leaking internal configuration details to clients.
  - Using the standalone **`bfl-local` `0.1.0` wheel** (`DEFAULT_WORKFLOW_CONFIG`, zero `shop_api` imports, no `bfl-benchmark-app` on `PYTHONPATH`, no `pytest-django`, no live Gemini calls), the `bfl-local` CLI (`analyze` → `draft` → `approve` → `generate`) emitted a non-database multipart PNG regression test without manually writing its test logic (`SHA-256: 37a2e597efe1...`).
  - Running the **exact same generated test file** across three states produced the expected outcomes:
    - **Buggy:** failed (`exit 1`, `assert 422 == 502`)
    - **Fixed** (raising `RuntimeError` so it flows through the view's existing generic HTTP `502` handler): **passed (`exit 0`, `1 passed in 0.18s`)**
    - **Reintroduced:** failed again (`exit 1`, `assert 422 == 502`)
  - All **7 existing Ledger AI unit tests** passed as a safety check.
  - **Zero** original files in Ledger AI, the BFL server, or `bfl-sdk` were modified.

> **Honest scope note:** Stage 4 demonstrates compatibility with **one** independent Django application, not every Django project or architecture. Temporary disposable copies and generated test files used during verification were deleted after each run.

## C. Current Limitations

- **Developer decisions are still required** for details that cannot be safely guessed from code (expected status codes, response schemas, multipart upload specs, and overriding `response_mode` when a draft builder infers `'exception'` for a view-caught error).
- **Static analyzer discovery is incomplete** for some Django patterns (method-local serializers, `parser_classes`, broad `try/except` blocks, tests outside `BASE_DIR`, and external service boundaries).
- **Packaging gap (resolved locally):** Reusable tooling now lives in the independent `bfl-local` package (installable from a local wheel or editable checkout). It is **not** yet published to PyPI or bundled with `bfl-sdk`.
- **Non-ORM test bootstrap:** Running generated tests without `pytest-django` currently requires the host environment to initialize Django (`django.setup()`), and generated tests import `regression_contracts.runtime` on `PYTHONPATH`.
