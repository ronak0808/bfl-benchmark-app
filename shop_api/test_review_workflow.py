from io import StringIO
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from regression_contracts import registry
from regression_contracts.approved_store import (
    ApprovedStoreError,
    load_approved_contracts_by_key,
    load_approved_store,
    save_approved_contract,
    validate_approved_recipe,
)
from regression_contracts.fixtures import BENCHMARK_WORKFLOW_CONFIG
from regression_contracts.draft_builder import build_draft_contract
from regression_contracts.generator import generate_test_for_incident
from regression_contracts.review_workflow import (
    assemble_approved_recipe,
    get_applicable_policies,
)

INC_3_BUG_01 = {
    'id': 3,
    'request_id': '1abb6626-5e69-4c31-96eb-559edc30b78d',
    'method': 'GET',
    'route': 'api/orders/<int:pk>/unit-average/',
    'exception_type': 'ZeroDivisionError',
}
INC_4_BUG_02 = {
    'id': 4,
    'request_id': 'a858ad1c-40ef-409a-a1a9-c4fd1c6d3fd3',
    'method': 'POST',
    'route': 'api/orders/<int:pk>/shipping-label/',
    'exception_type': 'KeyError',
}
INC_11_BUG_09 = {
    'id': 11,
    'request_id': 'd73f5cf3-4ec4-494c-97b2-b5f672e1aada',
    'method': 'POST',
    'route': 'api/products/bulk-register/',
    'exception_type': 'IntegrityError',
}
INC_12_BUG_10 = {
    'id': 12,
    'request_id': 'b1f3ec49-03fc-4b05-89d2-aaf776181161',
    'method': 'POST',
    'route': 'api/orders/<int:pk>/charge/',
    'exception_type': 'PaymentGatewayUnavailable',
}

# Explicit developer decisions (mirroring what a reviewer approves interactively/via JSON).
REVIEW_CASES = [
    (
        INC_3_BUG_01,
        {
            'fixture_key': 'seed_empty_order',
            'expected_status': 200,
            'expected_json_template': {'order_id': '__CTX_ORDER_ID__', 'unit_average': None},
        },
    ),
    (
        INC_4_BUG_02,
        {
            'fixture_key': 'seed_empty_order',
            'missing_field_policy': 'return_400',
            'json_body': {},
        },
    ),
    (
        INC_11_BUG_09,
        {
            'fixture_key': 'seed_products_with_existing_sku',
            'expected_status': 400,
            'json_body': {
                'products': [
                    {
                        'sku': 'SKU-NEW-900',
                        'name': 'Rollback Check Cable',
                        'unit_price': '19.99',
                        'stock_quantity': 10,
                    },
                    {
                        'sku': 'SKU-KB-100',
                        'name': 'Duplicate Keyboard',
                        'unit_price': '120.00',
                        'stock_quantity': 5,
                    },
                ]
            },
            'pre_fix_exception_import': 'from django.db import IntegrityError',
            'rollback_policy': 'reject_whole_batch',
            'absent_skus': ['SKU-NEW-900'],
            'preserved_sku': 'SKU-KB-100',
        },
    ),
    (
        INC_12_BUG_10,
        {
            'fixture_key': 'seed_standard_order',
            'expected_status': 503,
            'json_body': {'simulate_outage': True},
            'credential_redaction_policy': 'replace_with_redacted',
        },
    ),
]


def test_full_review_approve_reload_and_generate_for_all_four_bugs(tmp_path, monkeypatch):
    store_path = tmp_path / '.bfl' / 'approved_contracts.json'
    out_dir = tmp_path / 'generated'

    for idx, (incident, decisions) in enumerate(REVIEW_CASES):
        inc_file = tmp_path / f'inc_{idx}.json'
        dec_file = tmp_path / f'dec_{idx}.json'
        inc_file.write_text(json.dumps(incident), encoding='utf-8')
        dec_file.write_text(json.dumps(decisions), encoding='utf-8')

        stdout = StringIO()
        call_command(
            'review_bfl_test',
            '--incident-json',
            str(inc_file),
            '--decisions-json',
            str(dec_file),
            '--store',
            str(store_path),
            '--approve',
            '--save-policies',
            stdout=stdout,
        )
        assert 'Saved approved recipe' in stdout.getvalue()

    reloaded = load_approved_store(store_path, workflow_config=BENCHMARK_WORKFLOW_CONFIG)
    assert reloaded['schema_version'] == '1.0'
    assert len(reloaded['contracts']) == 4
    assert reloaded['policies'] == {
        'credential_redaction_policy': 'replace_with_redacted',
        'duplicate_record_policy': 'reject_whole_batch',
        'missing_field_policy': 'return_400',
    }
    # Check provenance tags are persisted cleanly.
    for recipe in reloaded['contracts']:
        assert recipe['provenance']['url_name'] == 'discovered'
        assert recipe['provenance']['fixture_key'] == 'developer_approved'
        assert recipe['provenance']['expected_status'] == 'developer_approved'

    # Prove generation works purely from approved JSON store with Python registry cleared.
    monkeypatch.setattr(registry, 'CONTRACT_BY_KEY', {})
    monkeypatch.setattr(registry, 'CONTRACTS', ())
    json_contracts = load_approved_contracts_by_key(
        store_path,
        include_registry=False,
        workflow_config=BENCHMARK_WORKFLOW_CONFIG,
    )
    assert len(json_contracts) == 4

    for idx, (incident, _) in enumerate(REVIEW_CASES):
        inc_file = tmp_path / f'inc_{idx}.json'
        for mode in ('reproduce', 'regression'):
            gen = generate_test_for_incident(
                incident,
                mode=mode,
                contracts=json_contracts,
                workflow_config=BENCHMARK_WORKFLOW_CONFIG,
            )
            assert 'disable_bfl_reporting(settings)' in gen.code
            assert 'pytest.skip(' not in gen.code
            assert 'sk_test_fake_0000_not_real' not in gen.code

        call_command(
            'generate_bfl_test',
            '--incident-json',
            str(inc_file),
            '--mode',
            'regression',
            '--out-dir',
            str(out_dir),
            '--approved-store',
            str(store_path),
            stdout=StringIO(),
        )

    assert len(list(out_dir.glob('*_regression.py'))) == 4
    assert 'sk_test_fake_0000_not_real' not in store_path.read_text(encoding='utf-8')


def test_policies_apply_only_where_directly_applicable():
    saved_policies = {
        'duplicate_record_policy': 'reject_whole_batch',
        'missing_field_policy': 'return_400',
        'credential_redaction_policy': 'replace_with_redacted',
        'db_isolation_policy': 'transaction_on_atomic_db_error',
    }

    d1 = build_draft_contract(INC_3_BUG_01)
    assert get_applicable_policies(d1, saved_policies) == {}

    d2 = build_draft_contract(INC_4_BUG_02)
    assert get_applicable_policies(d2, saved_policies) == {'missing_field_policy': 'return_400'}

    d9 = build_draft_contract(INC_11_BUG_09)
    assert get_applicable_policies(d9, saved_policies) == {
        'duplicate_record_policy': 'reject_whole_batch',
        'db_isolation_policy': 'transaction_on_atomic_db_error',
    }

    d10 = build_draft_contract(INC_12_BUG_10)
    assert get_applicable_policies(d10, saved_policies) == {
        'credential_redaction_policy': 'replace_with_redacted',
    }

    # Reusing missing_field_policy supplies expected_status=400 without re-asking.
    recipe, _ = assemble_approved_recipe(
        d2,
        {'fixture_key': 'seed_empty_order', 'json_body': {}},
        existing_policies=saved_policies,
        use_policies=True,
        workflow_config=BENCHMARK_WORKFLOW_CONFIG,
    )
    assert recipe['expected_status'] == 400
    assert recipe['provenance']['expected_status'] == 'inferred'


def test_rejects_malicious_invalid_duplicate_and_secret_recipes(tmp_path):
    base_recipe = {
        'contract_id': 'safe-test-contract',
        'match': {
            'method': 'GET',
            'route': 'api/orders/<int:pk>/unit-average/',
            'exception_type': 'ZeroDivisionError',
        },
        'url_name': 'order-unit-average',
        'fixture_key': 'seed_empty_order',
        'uses_transaction': False,
        'request_method': 'get',
        'query_params': [],
        'json_body': None,
        'pre_fix_exception_import': '',
        'pre_fix_exception_name': 'ZeroDivisionError',
        'expected_status': 200,
        'expected_json_template': None,
        'verify_no_partial_db': False,
        'absent_skus': [],
        'preserved_sku': None,
        'response_mode': 'exception',
        'forbidden_response_patterns': [],
        'provenance': {},
    }

    # Malicious import path.
    with pytest.raises(ApprovedStoreError, match='pre_fix_exception_import'):
        validate_approved_recipe(
            {**base_recipe, 'pre_fix_exception_import': 'import os; os.system("id")'},
            workflow_config=BENCHMARK_WORKFLOW_CONFIG,
        )

    # Arbitrary fixture key not in allowlist.
    with pytest.raises(ApprovedStoreError, match='fixture_key'):
        validate_approved_recipe(
            {**base_recipe, 'fixture_key': 'evil_fixture'},
            workflow_config=BENCHMARK_WORKFLOW_CONFIG,
        )

    # Secret literal embedded in JSON template.
    with pytest.raises(ApprovedStoreError, match='Secret-like'):
        validate_approved_recipe(
            {**base_recipe, 'expected_json_template': {'token': 'sk_test_leak_123456789'}},
            workflow_config=BENCHMARK_WORKFLOW_CONFIG,
        )

    # Unexpected executable field.
    with pytest.raises(ApprovedStoreError, match='Unexpected'):
        validate_approved_recipe(
            {**base_recipe, 'code': 'eval("1")'},
            workflow_config=BENCHMARK_WORKFLOW_CONFIG,
        )

    # Duplicate prevention & explicit replace.
    store_path = tmp_path / 'approved.json'
    save_approved_contract(
        base_recipe,
        path=store_path,
        workflow_config=BENCHMARK_WORKFLOW_CONFIG,
    )
    with pytest.raises(ApprovedStoreError, match='already approved'):
        save_approved_contract(
            base_recipe,
            path=store_path,
            workflow_config=BENCHMARK_WORKFLOW_CONFIG,
        )
    res = save_approved_contract(
        {**base_recipe, 'expected_status': 400},
        path=store_path,
        allow_replace=True,
        workflow_config=BENCHMARK_WORKFLOW_CONFIG,
    )
    assert res['replaced'] is True
    assert (
        load_approved_store(
            store_path,
            workflow_config=BENCHMARK_WORKFLOW_CONFIG,
        )['contracts'][0]['expected_status']
        == 400
    )

    # Duplicate JSON keys rejected on load.
    dup_path = tmp_path / 'dup.json'
    dup_path.write_text(
        '{"schema_version": "1.0", "schema_version": "1.0", "policies": {}, "contracts": []}',
        encoding='utf-8',
    )
    with pytest.raises(ApprovedStoreError, match='Duplicate JSON key'):
        load_approved_store(dup_path)

    # Unsupported schema_version rejected.
    ver_path = tmp_path / 'ver.json'
    ver_path.write_text(
        '{"schema_version": "9.9", "policies": {}, "contracts": []}',
        encoding='utf-8',
    )
    with pytest.raises(ApprovedStoreError, match='schema_version'):
        load_approved_store(ver_path)


def test_preview_only_and_interactive_cancellation_leave_store_unchanged(
    tmp_path, monkeypatch
):
    store_path = tmp_path / 'approved.json'
    inc_file = tmp_path / 'inc.json'
    dec_file = tmp_path / 'dec.json'
    inc_file.write_text(json.dumps(INC_3_BUG_01), encoding='utf-8')
    dec_file.write_text(
        json.dumps({'fixture_key': 'seed_empty_order', 'expected_status': 200}),
        encoding='utf-8',
    )

    # Seed store with one recipe first.
    existing_recipe, _ = assemble_approved_recipe(
        build_draft_contract(INC_4_BUG_02),
        {'fixture_key': 'seed_empty_order', 'expected_status': 400, 'json_body': {}},
        workflow_config=BENCHMARK_WORKFLOW_CONFIG,
    )
    save_approved_contract(
        existing_recipe,
        path=store_path,
        workflow_config=BENCHMARK_WORKFLOW_CONFIG,
    )
    original_bytes = store_path.read_bytes()

    # Non-interactive without --approve is preview-only.
    out = StringIO()
    call_command(
        'review_bfl_test',
        '--incident-json',
        str(inc_file),
        '--decisions-json',
        str(dec_file),
        '--store',
        str(store_path),
        stdout=out,
    )
    assert 'not modified' in out.getvalue()
    assert store_path.read_bytes() == original_bytes

    # Interactive cancellation ('N' at approval prompt) leaves store untouched.
    answers = iter(
        [
            'order-unit-avg-interactive',
            'seed_empty_order',
            '200',
            '',
            'N',
        ]
    )
    monkeypatch.setattr('builtins.input', lambda _prompt='': next(answers))
    cancel_out = StringIO()
    call_command(
        'review_bfl_test',
        '--incident-json',
        str(inc_file),
        '--store',
        str(store_path),
        stdout=cancel_out,
    )
    assert 'not modified' in cancel_out.getvalue()
    assert store_path.read_bytes() == original_bytes

    # --approve without --decisions-json is rejected.
    with pytest.raises(CommandError, match='requires --decisions-json'):
        call_command(
            'review_bfl_test',
            '--incident-json',
            str(inc_file),
            '--store',
            str(store_path),
            '--approve',
        )
