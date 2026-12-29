import copy
from io import StringIO
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from regression_contracts import registry
from bfl_local.analyzer import analyze_django_app
from bfl_local.draft_builder import (
    InvalidDraftIncidentError,
    build_draft_contract,
    compare_draft_with_existing_contracts,
)
from shop_api.models import Customer, Discount, Order, OrderItem, Product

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


@pytest.fixture(scope='module')
def app_analysis():
    return analyze_django_app()


@pytest.mark.parametrize(
    'incident,expected_url_name',
    [
        (INC_3_BUG_01, 'order-unit-average'),
        (INC_4_BUG_02, 'order-shipping-label'),
        (INC_11_BUG_09, 'product-bulk-register'),
        (INC_12_BUG_10, 'order-charge'),
    ],
)
def test_matches_all_four_real_incidents_with_slash_and_case_normalization(
    app_analysis, incident, expected_url_name
):
    variant = {
        **incident,
        'method': incident['method'].lower(),
        'route': '/' + incident['route'],
    }
    draft = build_draft_contract(variant, analysis=app_analysis)
    assert draft['match']['matched'] is True
    assert draft['match']['status'] == 'matched'
    assert draft['endpoint']['url_name']['value'] == expected_url_name
    assert draft['endpoint']['url_name']['status'] == 'discovered'


def test_route_method_mismatch_and_unknown_exception(app_analysis):
    route_miss = build_draft_contract(
        {
            'id': 100,
            'method': 'GET',
            'route': 'api/does-not-exist/',
            'exception_type': 'RuntimeError',
        },
        analysis=app_analysis,
    )
    assert route_miss['match']['matched'] is False
    assert route_miss['match']['status'] == 'unmatched'
    assert route_miss['endpoint'] is None

    method_miss = build_draft_contract(
        {
            'id': 101,
            'method': 'DELETE',
            'route': 'api/orders/<int:pk>/unit-average/',
            'exception_type': 'ZeroDivisionError',
        },
        analysis=app_analysis,
    )
    assert method_miss['match']['matched'] is False
    assert method_miss['match']['status'] == 'unmatched'
    assert 'GET' in method_miss['match']['reason']
    assert method_miss['match']['candidates'][0]['url_name'] == 'order-unit-average'

    unknown_exc = build_draft_contract(
        {
            **INC_3_BUG_01,
            'exception_type': 'UnexpectedCustomError',
        },
        analysis=app_analysis,
    )
    assert unknown_exc['match']['matched'] is True
    assert unknown_exc['match']['exception_match'] == 'not_statically_proven'
    assert unknown_exc['failure_evidence']['exception_type']['status'] == 'needs_decision'


def test_ambiguous_endpoint_match_is_rejected(app_analysis):
    synthetic = copy.deepcopy(app_analysis)
    duplicate = copy.deepcopy(
        next(ep for ep in synthetic['endpoints'] if ep['url_name'] == 'order-unit-average')
    )
    duplicate['url_name'] = 'duplicate-unit-average'
    synthetic['endpoints'].append(duplicate)

    draft = build_draft_contract(INC_3_BUG_01, analysis=synthetic)
    assert draft['match']['matched'] is False
    assert draft['match']['status'] == 'ambiguous'
    assert len(draft['match']['candidates']) == 2
    assert draft['endpoint'] is None


def test_bug_01_draft_discovers_structure_and_leaves_oracle_unresolved(app_analysis):
    draft = build_draft_contract(INC_3_BUG_01, analysis=app_analysis)
    assert draft['reproduction_proposal']['response_mode']['status'] == 'inferred'
    assert draft['reproduction_proposal']['response_mode']['value'] == 'exception'
    assert 'seed_benchmark' in draft['reproduction_proposal']['fixture_candidates']['value']['seed_commands']
    assert any(
        inv['kind'] == 'zero_denominator_case'
        for inv in draft['regression_proposal']['structural_invariants']
    )
    assert draft['regression_proposal']['expected_status']['status'] == 'needs_decision'
    assert draft['regression_proposal']['expected_status']['value'] is None
    assert draft['regression_proposal']['expected_response_body']['status'] == 'needs_decision'


def test_bug_02_draft_discovers_json_field_access_and_leaves_400_unresolved(app_analysis):
    draft = build_draft_contract(INC_4_BUG_02, analysis=app_analysis)
    accesses = draft['failure_evidence']['json_field_accesses']['value']
    assert any(
        item['target'].endswith('metadata')
        and item['path'] == ['address', 'postal_code']
        for item in accesses
    )
    assert any(
        inv['kind'] == 'missing_json_key_guard'
        for inv in draft['regression_proposal']['structural_invariants']
    )
    assert draft['regression_proposal']['expected_status']['status'] == 'needs_decision'
    assert draft['regression_proposal']['expected_status']['value'] is None
    decision_fields = {d['field'] for d in draft['needs_decision']}
    assert {'expected_status', 'expected_response_body', 'fixture_selection', 'request_body'}.issubset(
        decision_fields
    )


def test_bug_09_draft_discovers_unique_constraint_atomic_and_rollback_decision(app_analysis):
    draft = build_draft_contract(INC_11_BUG_09, analysis=app_analysis)
    assert 'products' in draft['failure_evidence']['request_data_keys']['value']
    assert draft['reproduction_proposal']['uses_transaction']['status'] == 'discovered'
    assert draft['reproduction_proposal']['uses_transaction']['value'] is True
    assert draft['reproduction_proposal']['pytest_django_db_transaction']['status'] == 'inferred'
    assert draft['reproduction_proposal']['pytest_django_db_transaction']['value'] is True
    assert any(
        c['model'] == 'shop_api.Product' and c['fields'] == ['sku']
        for c in draft['failure_evidence']['model_constraints']['value']
    )
    assert draft['regression_proposal']['rollback_check']['status'] == 'inferred'
    assert draft['regression_proposal']['rollback_check']['value'] is True
    assert draft['regression_proposal']['expected_status']['status'] == 'needs_decision'
    assert 'rollback_policy' in {d['field'] for d in draft['needs_decision']}


def test_bug_10_draft_discovers_drf_503_and_redaction_decision_without_secret(app_analysis):
    draft = build_draft_contract(INC_12_BUG_10, analysis=app_analysis)
    assert draft['match']['exception_match'] == 'direct_api_exception'
    assert 'simulate_outage' in draft['failure_evidence']['request_data_keys']['value']
    assert draft['reproduction_proposal']['response_mode']['status'] == 'discovered'
    assert draft['reproduction_proposal']['response_mode']['value'] == 'drf_response'
    assert draft['reproduction_proposal']['pre_fix_status_code']['status'] == 'discovered'
    assert draft['reproduction_proposal']['pre_fix_status_code']['value'] == 503
    assert draft['regression_proposal']['expected_status']['status'] == 'needs_decision'
    assert draft['regression_proposal']['credential_leak_check']['status'] == 'inferred'
    assert 'credential_redaction_policy' in {d['field'] for d in draft['needs_decision']}

    serialized = json.dumps(draft, sort_keys=True)
    assert 'sk_test_fake_0000_not_real' not in serialized
    assert 'bfl_pk_' not in serialized


def test_draft_builder_does_not_read_existing_contracts(app_analysis, monkeypatch):
    baseline = build_draft_contract(INC_3_BUG_01, analysis=app_analysis)
    monkeypatch.setattr(registry, 'CONTRACT_BY_KEY', {})
    monkeypatch.setattr(registry, 'CONTRACTS', ())
    after_clearing = build_draft_contract(INC_3_BUG_01, analysis=app_analysis)
    assert after_clearing == baseline


def test_comparison_evaluates_existing_contracts_honestly(app_analysis):
    for incident, expected_id in (
        (INC_3_BUG_01, 'order-unit-average-zero-div'),
        (INC_4_BUG_02, 'order-shipping-label-missing-address'),
        (INC_11_BUG_09, 'product-bulk-register-duplicate-sku'),
        (INC_12_BUG_10, 'order-charge-gateway-unavailable-leak'),
    ):
        draft = build_draft_contract(incident, analysis=app_analysis)
        ev = compare_draft_with_existing_contracts(draft, contracts=registry.CONTRACT_BY_KEY)
        assert ev['has_existing_contract'] is True
        assert ev['contract_id'] == expected_id
        assert ev['fields']['url_name'] == 'discovered'
        assert ev['fields']['expected_status'] == 'unresolved'
        assert ev['fields']['fixture_key'] == 'unresolved'
        assert 'sk_test_fake_0000_not_real' not in json.dumps(ev)


def test_strict_input_validation_and_untrusted_field_isolation(app_analysis):
    for bad in (
        'not-a-dict',
        {'method': 'GET;DROP', 'route': 'api/x/', 'exception_type': 'ValueError'},
        {'method': 'GET', 'route': 'api/x/?token=secret', 'exception_type': 'ValueError'},
        {'method': 'GET', 'route': 'api/x/', 'exception_type': 'eval("1")'},
        {**INC_3_BUG_01, 'id': True},
        {**INC_3_BUG_01, 'request_id': 'not-a-uuid'},
    ):
        with pytest.raises(InvalidDraftIncidentError):
            build_draft_contract(bad, analysis=app_analysis)

    dirty = {
        **INC_3_BUG_01,
        'exception_message': 'api_key=sk_test_should_never_leak',
        'stack_trace': 'evil_frame',
    }
    clean_draft = build_draft_contract(INC_3_BUG_01, analysis=app_analysis)
    dirty_draft = build_draft_contract(dirty, analysis=app_analysis)
    assert dirty_draft == clean_draft
    assert 'sk_test_should_never_leak' not in json.dumps(dirty_draft)


def test_draft_output_is_deterministic(app_analysis):
    first = json.dumps(build_draft_contract(INC_11_BUG_09, analysis=app_analysis), sort_keys=True)
    second = json.dumps(build_draft_contract(INC_11_BUG_09, analysis=app_analysis), sort_keys=True)
    assert first == second


@pytest.mark.django_db
def test_draft_bfl_test_cli_modes_and_no_db_writes(tmp_path):
    before_counts = (
        Customer.objects.count(),
        Product.objects.count(),
        Discount.objects.count(),
        Order.objects.count(),
        OrderItem.objects.count(),
    )
    inc_path = tmp_path / 'inc12.json'
    inc_path.write_text(json.dumps(INC_12_BUG_10), encoding='utf-8')

    text_out = StringIO()
    call_command(
        'draft_bfl_test',
        '--incident-json',
        str(inc_path),
        '--compare-existing',
        stdout=text_out,
    )
    assert 'BFL Draft Contract Report' in text_out.getvalue()
    assert 'order-charge-gateway-unavailable-leak' in text_out.getvalue()

    json_out = StringIO()
    call_command(
        'draft_bfl_test',
        '--incident-json',
        str(inc_path),
        '--format',
        'json',
        '--compare-existing',
        stdout=json_out,
    )
    parsed = json.loads(json_out.getvalue())
    assert parsed['evaluation']['contract_id'] == 'order-charge-gateway-unavailable-leak'
    assert 'sk_test_fake_0000_not_real' not in json_out.getvalue()

    bad_path = tmp_path / 'bad.json'
    bad_path.write_text('{not json', encoding='utf-8')
    with pytest.raises(CommandError, match='Unable to read valid JSON'):
        call_command('draft_bfl_test', '--incident-json', str(bad_path))

    after_counts = (
        Customer.objects.count(),
        Product.objects.count(),
        Discount.objects.count(),
        Order.objects.count(),
        OrderItem.objects.count(),
    )
    assert after_counts == before_counts
