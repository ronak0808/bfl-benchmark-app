from io import StringIO
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import include, path

from regression_contracts.analyzer import (
    _analyze_handler_ast,
    _discover_api_exceptions,
    _discover_testing_infra,
    analyze_django_app,
    redact_secret_text,
)
from shop_api.models import Customer, Discount, Order, OrderItem, Product
from shop_api.views import OrderChargeView, OrderUnitAverageView


def test_discovers_all_benchmark_routes_and_converters():
    report = analyze_django_app()
    routes = {(ep['method'], ep['route'], ep['url_name']) for ep in report['endpoints']}
    unique_routes = {ep['route'] for ep in report['endpoints']}

    # All 13 distinct shop_api URL patterns (14 method+route operations).
    assert len(unique_routes) == 13
    assert len(routes) == 14
    assert ('GET', 'api/products/', 'product-list-create') in routes
    assert ('POST', 'api/products/', 'product-list-create') in routes
    assert ('GET', 'api/orders/<int:pk>/unit-average/', 'order-unit-average') in routes
    assert ('POST', 'api/orders/<int:pk>/shipping-label/', 'order-shipping-label') in routes
    assert ('POST', 'api/products/bulk-register/', 'product-bulk-register') in routes
    assert ('POST', 'api/orders/<int:pk>/charge/', 'order-charge') in routes

    unit_avg = next(
        ep for ep in report['endpoints'] if ep['url_name'] == 'order-unit-average'
    )
    assert unit_avg['path_converters'] == [{'name': 'pk', 'converter': 'int'}]
    assert unit_avg['view']['kind'] == 'cbv'
    assert unit_avg['view']['name'] == 'OrderUnitAverageView'
    assert unit_avg['view']['permission_classes'] == 'inherited'


def test_discovers_nested_url_resolvers():
    nested_patterns = [
        path(
            'v1/',
            include(
                [
                    path(
                        'shop/',
                        include(
                            [
                                path(
                                    'orders/<int:pk>/unit-average/',
                                    OrderUnitAverageView.as_view(),
                                    name='nested-unit-avg',
                                ),
                                path(
                                    'orders/<int:pk>/charge/',
                                    OrderChargeView.as_view(),
                                    name='nested-charge',
                                ),
                            ]
                        ),
                    )
                ]
            ),
        )
    ]
    report = analyze_django_app(url_patterns=nested_patterns)
    routes = {(ep['method'], ep['route'], ep['url_name']) for ep in report['endpoints']}
    assert routes == {
        ('GET', 'v1/shop/orders/<int:pk>/unit-average/', 'nested-unit-avg'),
        ('POST', 'v1/shop/orders/<int:pk>/charge/', 'nested-charge'),
    }


def test_discovers_local_models_fields_and_constraints_without_venv_apps():
    report = analyze_django_app()
    assert report['project']['local_apps'] == ['shop_api']
    assert sorted(report['models'].keys()) == [
        'shop_api.Customer',
        'shop_api.Discount',
        'shop_api.Order',
        'shop_api.OrderItem',
        'shop_api.Product',
    ]

    product_fields = {f['name']: f for f in report['models']['shop_api.Product']['fields']}
    assert product_fields['sku']['unique'] is True
    assert product_fields['unit_price']['type'] == 'DecimalField'
    assert 'MinValueValidator' in product_fields['unit_price']['validators']

    order_fields = {f['name']: f for f in report['models']['shop_api.Order']['fields']}
    assert order_fields['discount']['null'] is True
    assert order_fields['discount']['related_model'] == 'shop_api.Discount'
    assert order_fields['discount']['on_delete'] == 'SET_NULL'
    assert order_fields['metadata']['type'] == 'JSONField'

    item_constraints = report['models']['shop_api.OrderItem']['constraints']
    assert item_constraints == [
        {
            'name': 'unique_order_item_product',
            'type': 'UniqueConstraint',
            'fields': ['order', 'product'],
        }
    ]


def test_extracts_request_keys_json_access_atomic_and_api_exceptions():
    report = analyze_django_app()
    by_key = {(ep['method'], ep['url_name']): ep for ep in report['endpoints']}

    # Query param extraction in get_queryset().
    products_get = by_key[('GET', 'product-list-create')]
    assert 'max_price' in products_get['request']['query_param_keys']

    # JSONField chained subscript extraction.
    shipping = by_key[('POST', 'order-shipping-label')]
    assert any(
        access['target'].endswith('metadata')
        and access['path'] == ['address', 'postal_code']
        for access in shipping['json_field_accesses']
    )

    # request.data.get() and transaction.atomic() context manager.
    bulk = by_key[('POST', 'product-bulk-register')]
    assert 'products' in bulk['request']['data_keys']
    assert bulk['transaction']['uses_atomic'] is True
    assert 'context_manager' in bulk['transaction']['kinds']
    assert 'Product.objects.create' in bulk['orm_operations']
    assert 'shop_api.Product' in bulk['models_referenced']

    # DRF APIException subclass status code and response_mode classification.
    charge = by_key[('POST', 'order-charge')]
    assert 'simulate_outage' in charge['request']['data_keys']
    assert charge['exception_classification']['response_mode'] == 'drf_response'
    assert charge['exception_classification']['status_codes'] == [503]
    assert 'PaymentGatewayUnavailable' in report['api_exceptions']
    assert report['api_exceptions']['PaymentGatewayUnavailable']['status_code'] == 503
    assert (
        report['api_exceptions']['PaymentGatewayUnavailable']['has_secret_like_literal']
        is True
    )

    # No explicit raise in handler -> conservative unknown classification.
    unit_avg = by_key[('GET', 'order-unit-average')]
    assert unit_avg['exception_classification']['response_mode'] == 'unknown'


def test_detects_atomic_decorator_and_dynamic_request_access(tmp_path):
    src = (
        'from django.db import transaction\n'
        'from rest_framework.views import APIView\n'
        'class ExampleView(APIView):\n'
        '    @transaction.atomic\n'
        '    def post(self, request):\n'
        '        k = "dynamic"\n'
        '        _ = request.data[k]\n'
        '        return None\n'
    )
    import ast

    tree = ast.parse(src)
    cls_node = tree.body[-1]
    method_node = cls_node.body[0]
    info = _analyze_handler_ast([method_node], 'app/views.py', {}, set(), {}, [])
    assert info['transaction']['uses_atomic'] is True
    assert info['transaction']['kinds'] == ['decorator']
    assert info['has_dynamic_request_access'] is True
    assert 'dynamic_request_access' in info['uncertainties']


def test_discovers_pytest_infrastructure_fixtures_and_seed_commands():
    report = analyze_django_app()
    testing = report['testing']
    assert testing['config_file'] == 'pytest.ini'
    assert testing['settings_module'] == 'shop_config.settings'
    assert testing['testpaths'] == ['shop_api']
    assert 'shop_api/tests.py' in testing['test_files']

    fixture_names = {f['name'] for f in testing['fixtures']}
    assert {'api_client', 'sample_customer', 'sample_product', 'sample_discount', 'sample_order'}.issubset(
        fixture_names
    )
    assert 'APIClient' in testing['api_client_classes']
    assert testing['uses_reverse'] is True
    assert testing['uses_django_db_transaction'] is True
    assert 'order-unit-average' in testing['url_name_references']

    seed_names = {cmd['name'] for cmd in testing['seed_commands']}
    assert 'seed_benchmark' in seed_names


def test_handles_syntax_errors_missing_files_and_never_executes_source(tmp_path):
    # File with module-level exception that would explode if imported or executed.
    bad_exc = tmp_path / 'boom.py'
    bad_exc.write_text(
        'raise RuntimeError("MUST_NOT_EXECUTE")\n'
        'from rest_framework.exceptions import APIException\n'
        'class FakeErr(APIException):\n'
        '    status_code = 502\n'
        '    default_detail = "fail token=synthetic_test_token_123456"\n',
        encoding='utf-8',
    )
    broken = tmp_path / 'broken.py'
    broken.write_text('def broken(:\n', encoding='utf-8')
    test_file = tmp_path / 'test_sample.py'
    test_file.write_text(
        'raise RuntimeError("TEST_MUST_NOT_EXECUTE")\n'
        'import pytest\n'
        '@pytest.fixture\n'
        'def helper_fixture():\n'
        '    return 1\n',
        encoding='utf-8',
    )

    findings = []
    cache = {}
    exceptions = _discover_api_exceptions(tmp_path, cache, findings)
    testing = _discover_testing_infra(tmp_path, {}, cache, findings)

    assert 'FakeErr' in exceptions
    assert exceptions['FakeErr']['status_code'] == 502
    assert exceptions['FakeErr']['has_secret_like_literal'] is True
    assert 'synthetic_test_token_123456' not in json.dumps(exceptions)
    assert 'synthetic_test_token_123456' not in json.dumps(findings)
    assert any(f['kind'] == 'parse_error' and f['source_file'] == 'broken.py' for f in findings)
    assert [f['name'] for f in testing['fixtures']] == ['helper_fixture']


def test_secret_redaction_and_no_secret_leaks_in_report():
    samples = [
        ('api_key=sk_test_example_9999', 'sk_test_example_9999'),
        ('Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig', 'eyJhbGciOiJIUzI1NiJ9'),
        ('password="super_secret_value"', 'super_secret_value'),
    ]
    for raw, secret_fragment in samples:
        redacted, had_secret = redact_secret_text(raw)
        assert had_secret is True
        assert secret_fragment not in redacted
        assert '[REDACTED]' in redacted

    report = analyze_django_app()
    serialized = json.dumps(report, sort_keys=True)
    assert 'sk_test_fake_0000_not_real' not in serialized
    assert 'bfl_pk_' not in serialized


def test_output_is_deterministic_across_runs():
    first = json.dumps(analyze_django_app(), indent=2, sort_keys=True)
    second = json.dumps(analyze_django_app(), indent=2, sort_keys=True)
    assert first == second


@pytest.mark.django_db
def test_command_formats_output_guards_and_makes_no_db_writes(tmp_path):
    before_counts = (
        Customer.objects.count(),
        Product.objects.count(),
        Discount.objects.count(),
        Order.objects.count(),
        OrderItem.objects.count(),
    )

    text_out = StringIO()
    call_command('analyze_bfl_app', stdout=text_out)
    assert 'BFL Static Analysis Summary' in text_out.getvalue()

    json_out = StringIO()
    call_command('analyze_bfl_app', '--format', 'json', stdout=json_out)
    parsed = json.loads(json_out.getvalue())
    assert parsed['schema_version'] == '1.0'
    assert parsed['summary']['endpoint_count'] == 14

    out_file = tmp_path / 'nested' / 'analysis.json'
    call_command('analyze_bfl_app', '--output', str(out_file), stdout=StringIO())
    assert out_file.is_file()
    assert json.loads(out_file.read_text(encoding='utf-8'))['schema_version'] == '1.0'

    with pytest.raises(CommandError, match='already exists'):
        call_command('analyze_bfl_app', '--output', str(out_file), stdout=StringIO())

    call_command(
        'analyze_bfl_app',
        '--output',
        str(out_file),
        '--force',
        stdout=StringIO(),
    )
    assert json.loads(out_file.read_text(encoding='utf-8')) == parsed

    after_counts = (
        Customer.objects.count(),
        Product.objects.count(),
        Discount.objects.count(),
        Order.objects.count(),
        OrderItem.objects.count(),
    )
    assert after_counts == before_counts
