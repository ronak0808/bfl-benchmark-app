"""Declarative application-owned regression test contracts."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ContractMatch:
    method: str
    route: str  # Canonical Django route template: no leading slash, trailing slash kept.
    exception_type: str


@dataclass(frozen=True)
class TestContract:
    contract_id: str
    match: ContractMatch
    url_name: str
    fixture_key: str
    uses_transaction: bool
    request_method: str
    query_params: tuple[tuple[str, str], ...]
    json_body: dict[str, Any] | None
    pre_fix_exception_import: str
    pre_fix_exception_name: str
    expected_status: int
    expected_json_template: dict[str, Any] | None
    verify_no_partial_db: bool
    absent_skus: tuple[str, ...]
    preserved_sku: str | None
    response_mode: str = 'exception'
    forbidden_response_patterns: tuple[str, ...] = ()


CONTRACTS: tuple[TestContract, ...] = (
    TestContract(
        contract_id='order-unit-average-zero-div',
        match=ContractMatch(
            method='GET',
            route='api/orders/<int:pk>/unit-average/',
            exception_type='ZeroDivisionError',
        ),
        url_name='order-unit-average',
        fixture_key='seed_empty_order',
        uses_transaction=False,
        request_method='get',
        query_params=(),
        json_body=None,
        pre_fix_exception_import='',
        pre_fix_exception_name='ZeroDivisionError',
        expected_status=200,
        expected_json_template={
            'order_id': '__CTX_ORDER_ID__',
            'unit_average': None,
        },
        verify_no_partial_db=False,
        absent_skus=(),
        preserved_sku=None,
    ),
    TestContract(
        contract_id='order-shipping-label-missing-address',
        match=ContractMatch(
            method='POST',
            route='api/orders/<int:pk>/shipping-label/',
            exception_type='KeyError',
        ),
        url_name='order-shipping-label',
        fixture_key='seed_empty_order',
        uses_transaction=False,
        request_method='post',
        query_params=(),
        json_body={},
        pre_fix_exception_import='',
        pre_fix_exception_name='KeyError',
        expected_status=400,
        expected_json_template=None,
        verify_no_partial_db=False,
        absent_skus=(),
        preserved_sku=None,
    ),
    TestContract(
        contract_id='product-bulk-register-duplicate-sku',
        match=ContractMatch(
            method='POST',
            route='api/products/bulk-register/',
            exception_type='IntegrityError',
        ),
        url_name='product-bulk-register',
        fixture_key='seed_products_with_existing_sku',
        uses_transaction=True,
        request_method='post',
        query_params=(),
        json_body={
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
        pre_fix_exception_import='from django.db import IntegrityError',
        pre_fix_exception_name='IntegrityError',
        expected_status=400,
        expected_json_template=None,
        verify_no_partial_db=True,
        absent_skus=('SKU-NEW-900',),
        preserved_sku='SKU-KB-100',
    ),
    TestContract(
        contract_id='order-charge-gateway-unavailable-leak',
        match=ContractMatch(
            method='POST',
            route='api/orders/<int:pk>/charge/',
            exception_type='PaymentGatewayUnavailable',
        ),
        url_name='order-charge',
        fixture_key='seed_standard_order',
        uses_transaction=False,
        request_method='post',
        query_params=(),
        json_body={'simulate_outage': True},
        pre_fix_exception_import='',
        pre_fix_exception_name='',
        expected_status=503,
        expected_json_template=None,
        verify_no_partial_db=False,
        absent_skus=(),
        preserved_sku=None,
        response_mode='drf_response',
        forbidden_response_patterns=(
            r'(?i)\bapi_key\s*=\s*(?!\[REDACTED\](?![A-Za-z0-9_]))\S+',
        ),
    ),
)

CONTRACT_BY_KEY: dict[tuple[str, str, str], TestContract] = {
    (c.match.method.upper(), c.match.route.lstrip('/'), c.match.exception_type): c
    for c in CONTRACTS
}
