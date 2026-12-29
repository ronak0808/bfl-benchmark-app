from io import StringIO
import json
import re

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from bfl_sdk.django import middleware as bfl_middleware
from regression_contracts import (
    CONTRACT_BY_KEY,
    CONTRACTS,
    ContractNotFoundError,
    GeneratedTestValidationError,
    InvalidIncidentMetadataError,
    generate_test_for_incident,
    match_contract,
    validate_generated_test_code,
)
from regression_contracts.fixtures import (
    FIXTURE_BUILDERS,
    disable_bfl_reporting,
    run_fixture,
)
from regression_contracts.generator import verify_contract_url
from shop_api.models import Order, Product

INCIDENT_3_BUG_01 = {
    'id': 3,
    'request_id': '1abb6626-5e69-4c31-96eb-559edc30b78d',
    'method': 'GET',
    'route': 'api/orders/<int:pk>/unit-average/',
    'exception_type': 'ZeroDivisionError',
}

INCIDENT_4_BUG_02 = {
    'id': 4,
    'request_id': 'a858ad1c-40ef-409a-a1a9-c4fd1c6d3fd3',
    'method': 'POST',
    'route': 'api/orders/<int:pk>/shipping-label/',
    'exception_type': 'KeyError',
}

INCIDENT_11_BUG_09 = {
    'id': 11,
    'request_id': 'd73f5cf3-4ec4-494c-97b2-b5f672e1aada',
    'method': 'POST',
    'route': 'api/products/bulk-register/',
    'exception_type': 'IntegrityError',
}

INCIDENT_12_BUG_10 = {
    'id': 12,
    'request_id': 'b1f3ec49-03fc-4b05-89d2-aaf776181161',
    'method': 'POST',
    'route': 'api/orders/<int:pk>/charge/',
    'exception_type': 'PaymentGatewayUnavailable',
}


def test_contracts_have_unique_ids_and_keys():
    ids = [c.contract_id for c in CONTRACTS]
    assert len(ids) == len(set(ids)) == 4
    assert len(CONTRACT_BY_KEY) == len(CONTRACTS)


def test_all_contracts_match_live_django_urlconf_and_registered_fixtures():
    for contract in CONTRACTS:
        verify_contract_url(contract)
        assert contract.fixture_key in FIXTURE_BUILDERS


@pytest.mark.django_db
def test_fixture_builders_satisfy_contract_preconditions():
    empty_ctx = run_fixture('seed_empty_order')
    empty_order = Order.objects.get(pk=empty_ctx['order_id'])
    assert empty_order.items.count() == 0
    assert 'address' not in empty_order.metadata
    assert empty_ctx['path_kwargs'] == {'pk': empty_order.id}

    standard_ctx = run_fixture('seed_standard_order')
    standard_order = Order.objects.get(pk=standard_ctx['order_id'])
    assert standard_order.metadata['seed_key'] == 'order-standard-no-discount'
    assert standard_ctx['path_kwargs'] == {'pk': standard_order.id}

    bulk_ctx = run_fixture('seed_products_with_existing_sku')
    assert bulk_ctx['before_count'] >= 1
    assert not Product.objects.filter(sku='SKU-NEW-900').exists()
    assert Product.objects.filter(sku='SKU-KB-100').exists()


@pytest.mark.django_db
def test_seed_empty_order_rejects_present_address_metadata(monkeypatch):
    run_fixture('seed_empty_order')
    empty_order = Order.objects.get(metadata__seed_key='order-empty-no-discount')
    empty_order.metadata = {**empty_order.metadata, 'address': {'postal_code': 'SW1A 1AA'}}
    empty_order.save()

    # Prevent seed_benchmark from resetting the modified row during the assertion check.
    monkeypatch.setattr('regression_contracts.fixtures.call_command', lambda *args, **kwargs: None)
    with pytest.raises(AssertionError, match='lack address metadata'):
        run_fixture('seed_empty_order')


def test_matching_normalizes_leading_slash_and_method_case():
    c1, n1 = match_contract(INCIDENT_3_BUG_01)
    assert c1.contract_id == 'order-unit-average-zero-div'
    assert n1['route'] == 'api/orders/<int:pk>/unit-average/'

    c1_slash, _ = match_contract(
        {
            **INCIDENT_3_BUG_01,
            'method': 'get',
            'route': '/api/orders/<int:pk>/unit-average/',
        }
    )
    assert c1_slash == c1

    c9, _ = match_contract(INCIDENT_11_BUG_09)
    assert c9.contract_id == 'product-bulk-register-duplicate-sku'

    c2, _ = match_contract(
        {
            **INCIDENT_4_BUG_02,
            'method': 'post',
            'route': '/api/orders/<int:pk>/shipping-label/',
        }
    )
    assert c2.contract_id == 'order-shipping-label-missing-address'
    assert c2.fixture_key == 'seed_empty_order'
    assert c2.json_body == {}
    assert c2.uses_transaction is False
    assert c2.response_mode == 'exception'

    c10, _ = match_contract(INCIDENT_12_BUG_10)
    assert c10.contract_id == 'order-charge-gateway-unavailable-leak'
    assert c10.fixture_key == 'seed_standard_order'
    assert c10.json_body == {'simulate_outage': True}
    assert c10.uses_transaction is False
    assert c10.expected_status == 503
    assert c10.response_mode == 'drf_response'
    assert c1.response_mode == 'exception'
    assert c1.forbidden_response_patterns == ()
    assert c9.response_mode == 'exception'
    assert c9.forbidden_response_patterns == ()

    with pytest.raises(ContractNotFoundError):
        match_contract({**INCIDENT_12_BUG_10, 'exception_type': 'APIException'})


def test_unmatched_and_invalid_incidents_are_rejected():
    with pytest.raises(ContractNotFoundError, match='No contract registered'):
        match_contract(
            {
                'id': 99,
                'method': 'GET',
                'route': 'api/unknown/',
                'exception_type': 'RuntimeError',
            }
        )

    for bad_input in (
        'not-a-dict',
        {'method': 'GET', 'route': 'api/x/'},
        {**INCIDENT_3_BUG_01, 'id': '3'},
        {**INCIDENT_3_BUG_01, 'id': True},
        {**INCIDENT_3_BUG_01, 'request_id': 'bad-uuid'},
    ):
        with pytest.raises(InvalidIncidentMetadataError):
            match_contract(bad_input)


@pytest.mark.parametrize(
    'incident',
    [INCIDENT_3_BUG_01, INCIDENT_4_BUG_02, INCIDENT_11_BUG_09, INCIDENT_12_BUG_10],
)
@pytest.mark.parametrize('mode', ['reproduce', 'regression'])
def test_generate_test_for_real_incidents_passes_validation(incident, mode):
    generated = generate_test_for_incident(incident, mode=mode)
    assert generated.filename.endswith(f'_{mode}.py')
    assert 'pytest.skip(' not in generated.code
    assert 'disable_bfl_reporting(settings)' in generated.code
    assert f"# Incident ID: {incident['id']}" in generated.code
    assert incident['request_id'] in generated.code
    assert 'exception_message' not in generated.code
    assert 'stack_trace' not in generated.code


def test_bug_10_generation_never_embeds_credentials_and_uses_response_mode():
    bug_10, _ = match_contract(INCIDENT_12_BUG_10)
    assert 'sk_test_fake' not in repr(bug_10)
    pattern = bug_10.forbidden_response_patterns[0]

    repro = generate_test_for_incident(INCIDENT_12_BUG_10, mode='reproduce')
    assert 'pytest.raises' not in repro.code
    assert 'assert response.status_code == 503' in repro.code
    assert 'assert response.data' in repro.code
    assert 'assert re.search(' in repro.code
    assert 'sk_test_fake' not in repro.code
    assert 'Retry-After' not in repro.code

    reg = generate_test_for_incident(INCIDENT_12_BUG_10, mode='regression')
    assert 'pytest.raises' not in reg.code
    assert 'assert response.status_code == 503' in reg.code
    assert 'assert response.data' in reg.code
    assert 'assert not re.search(' in reg.code
    assert 'sk_test_fake' not in reg.code
    assert 'Retry-After' not in reg.code

    # Verify pattern detects unredacted keys and accepts stripped or [REDACTED] forms.
    for leaking in (
        "{'detail': 'Payment gateway unavailable (api_key=sk_test_example_1234).'}",
        "{'detail': 'API_KEY = abcdef123'}",
        "{'detail': 'api_key=[REDACTED]_suffix'}",
    ):
        assert re.search(pattern, leaking), leaking

    for safe in (
        "{'detail': 'Payment gateway unavailable. Please retry later.'}",
        "{'detail': 'Payment gateway unavailable (api_key=[REDACTED]).'}",
        "{'detail': 'Payment gateway unavailable (api_key=[REDACTED], retry=true).'}",
        "{'detail': 'Payment gateway unavailable (api_key=[REDACTED]).', 'code': 'x'}",
    ):
        assert not re.search(pattern, safe), safe


def test_generator_ignores_untrusted_extra_fields():
    dirty = {
        **INCIDENT_3_BUG_01,
        'exception_message': "boom\nimport os; os.system('echo pwned')",
        'stack_trace': 'evil_frame',
        'request_body': {'password': 'secret'},
    }
    generated = generate_test_for_incident(dirty, mode='regression')
    assert 'pwned' not in generated.code
    assert 'secret' not in generated.code
    assert 'evil_frame' not in generated.code


def test_ast_validator_rejects_unsafe_or_incomplete_code():
    bug_09 = next(
        c for c in CONTRACTS if c.contract_id == 'product-bulk-register-duplicate-sku'
    )

    missing_tx = (
        'import pytest\n'
        '@pytest.mark.django_db\n'
        'def test_bad(settings):\n'
        '    disable_bfl_reporting(settings)\n'
        '    assert True\n'
    )
    with pytest.raises(GeneratedTestValidationError, match='django_db'):
        validate_generated_test_code(missing_tx, bug_09, 'regression')

    with_skip = (
        'import pytest\n'
        '@pytest.mark.django_db(transaction=True)\n'
        'def test_bad(settings):\n'
        '    disable_bfl_reporting(settings)\n'
        '    pytest.skip("skip")\n'
        '    assert True\n'
    )
    with pytest.raises(GeneratedTestValidationError, match='pytest.skip'):
        validate_generated_test_code(with_skip, bug_09, 'regression')

    with_eval = (
        'import pytest\n'
        '@pytest.mark.django_db(transaction=True)\n'
        'def test_bad(settings):\n'
        '    disable_bfl_reporting(settings)\n'
        '    eval("1+1")\n'
        '    assert True\n'
    )
    with pytest.raises(GeneratedTestValidationError, match='Forbidden call'):
        validate_generated_test_code(with_eval, bug_09, 'regression')

    bug_10, _ = match_contract(INCIDENT_12_BUG_10)
    missing_pattern = (
        'import pytest\n'
        '@pytest.mark.django_db\n'
        'def test_bad(settings):\n'
        '    disable_bfl_reporting(settings)\n'
        '    assert True\n'
    )
    with pytest.raises(GeneratedTestValidationError, match='re.search'):
        validate_generated_test_code(missing_pattern, bug_10, 'reproduce')
    with pytest.raises(GeneratedTestValidationError, match='re.search'):
        validate_generated_test_code(missing_pattern, bug_10, 'regression')

    drf_with_skip = (
        'import re\n'
        'import pytest\n'
        '@pytest.mark.django_db\n'
        'def test_bad(settings):\n'
        '    disable_bfl_reporting(settings)\n'
        '    pytest.skip("nope")\n'
        '    assert re.search("a", "b")\n'
    )
    with pytest.raises(GeneratedTestValidationError, match='pytest.skip'):
        validate_generated_test_code(drf_with_skip, bug_10, 'reproduce')


def test_disable_bfl_reporting_disables_settings_and_resets_cache(settings):
    settings.BFL = {
        'url': 'http://127.0.0.1:8000/api/ingest/incidents/',
        'api_key': 'bfl_pk_12345678_' + 'x' * 43,
        'enabled': True,
        'timeout': 2.0,
        'delivery_mode': 'sync',
    }
    disable_bfl_reporting(settings)
    assert settings.BFL['enabled'] is False
    assert settings.BFL['url'] == ''
    assert settings.BFL['api_key'] == ''
    assert bfl_middleware.get_django_client().config.is_active is False


def test_generate_bfl_test_cli_writes_file_and_rejects_unmatched(tmp_path):
    in_path = tmp_path / 'incident.json'
    out_dir = tmp_path / 'out'
    in_path.write_text(json.dumps(INCIDENT_3_BUG_01), encoding='utf-8')

    stdout = StringIO()
    call_command(
        'generate_bfl_test',
        '--incident-json',
        str(in_path),
        '--mode',
        'reproduce',
        '--out-dir',
        str(out_dir),
        stdout=stdout,
    )
    files = list(out_dir.glob('*.py'))
    assert len(files) == 1
    assert 'Generated reproduce test' in stdout.getvalue()

    bad_path = tmp_path / 'unknown.json'
    bad_path.write_text(
        json.dumps(
            {
                'id': 500,
                'method': 'GET',
                'route': 'api/unknown/',
                'exception_type': 'RuntimeError',
            }
        ),
        encoding='utf-8',
    )
    with pytest.raises(CommandError, match='No contract registered'):
        call_command(
            'generate_bfl_test',
            '--incident-json',
            str(bad_path),
            '--mode',
            'regression',
            '--out-dir',
            str(out_dir),
        )
