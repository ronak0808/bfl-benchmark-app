from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import threading
import uuid

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from rest_framework.settings import api_settings

from bfl_sdk.client import BFLClient
from bfl_sdk.config import BFLConfig
from bfl_sdk.django import drf as bfl_drf
from bfl_sdk.django import middleware as bfl_middleware
from shop_api.models import Order, Product


def _start_capture_server(status_code=201):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0'))
            body = self.rfile.read(length)
            received.append(
                {
                    'path': self.path,
                    'headers': {k.lower(): v for k, v in self.headers.items()},
                    'body': body,
                }
            )
            self.send_response(status_code)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"id": 1, "project": "bfl-benchmark-app"}')

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{server.server_port}/api/ingest/incidents/'
    return server, thread, url, received


def _assert_clean_payload(req, test_key, expected_method, expected_route, expected_type):
    assert req['path'] == '/api/ingest/incidents/'
    assert req['headers']['x-bfl-api-key'] == test_key
    assert req['headers']['content-type'] == 'application/json'

    raw_body = req['body'].decode('utf-8')
    for forbidden in (
        test_key,
        'query_secret_999',
        'cookie_secret_888',
        'header_secret_777',
        'custom_secret_666',
        'sk_test_fake_0000_not_real',
        'ground_truth_root_cause',
        'expected_fix',
    ):
        assert forbidden not in raw_body

    payload = json.loads(raw_body)
    assert set(payload.keys()) == {
        'request_id',
        'method',
        'route',
        'exception_type',
        'exception_message',
        'stack_trace',
    }
    uuid.UUID(payload['request_id'])
    assert payload['method'] == expected_method
    assert payload['route'] == expected_route
    assert payload['exception_type'] == expected_type
    assert len(payload['stack_trace']) >= 1
    for frame in payload['stack_trace']:
        assert set(frame.keys()) == {'filename', 'lineno', 'function'}
        assert isinstance(frame['lineno'], int)
    return payload


def test_bfl_adapters_are_registered_in_settings(settings):
    assert settings.MIDDLEWARE[-1] == 'bfl_sdk.django.middleware.BFLCaptureMiddleware'
    assert api_settings.EXCEPTION_HANDLER.__module__ == 'bfl_sdk.django.drf'
    assert api_settings.EXCEPTION_HANDLER.__name__ == 'bfl_exception_handler'
    assert settings.BFL['delivery_mode'] == 'sync'


@pytest.mark.django_db
def test_bug_01_sends_real_sync_http_post_without_sensitive_request_data(monkeypatch):
    call_command('seed_benchmark', stdout=StringIO())
    empty_order = Order.objects.get(metadata__seed_key='order-empty-no-discount')
    test_key = 'bfl_pk_11223344_' + 't' * 43

    server, thread, url, received = _start_capture_server(status_code=201)
    try:
        client_sdk = BFLClient(
            BFLConfig(
                url=url,
                api_key=test_key,
                enabled=True,
                timeout=2.0,
                delivery_mode='sync',
            )
        )
        monkeypatch.setattr(bfl_middleware, 'get_django_client', lambda: client_sdk)
        monkeypatch.setattr(bfl_drf, 'get_django_client', lambda: client_sdk)

        django_client = Client(raise_request_exception=False)
        response = django_client.get(
            reverse('order-unit-average', args=[empty_order.id]) + '?token=query_secret_999',
            HTTP_COOKIE='sessionid=cookie_secret_888',
            HTTP_AUTHORIZATION='Bearer header_secret_777',
            HTTP_X_CUSTOM_SECRET='custom_secret_666',
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    assert response.status_code == 500
    assert len(received) == 1
    _assert_clean_payload(
        received[0],
        test_key,
        'GET',
        'api/orders/<int:pk>/unit-average/',
        'ZeroDivisionError',
    )


@pytest.mark.django_db
def test_bug_01_preserves_500_when_bfl_returns_error(monkeypatch):
    call_command('seed_benchmark', stdout=StringIO())
    empty_order = Order.objects.get(metadata__seed_key='order-empty-no-discount')
    test_key = 'bfl_pk_11223344_' + 'e' * 43

    server, thread, url, received = _start_capture_server(status_code=503)
    try:
        client_sdk = BFLClient(
            BFLConfig(
                url=url,
                api_key=test_key,
                enabled=True,
                timeout=2.0,
                delivery_mode='sync',
            )
        )
        monkeypatch.setattr(bfl_middleware, 'get_django_client', lambda: client_sdk)
        monkeypatch.setattr(bfl_drf, 'get_django_client', lambda: client_sdk)

        django_client = Client(raise_request_exception=False)
        response = django_client.get(reverse('order-unit-average', args=[empty_order.id]))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    assert response.status_code == 500
    assert len(received) == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    'bug_id,method,url_builder,body,expected_status,expected_route,expected_exception',
    [
        (
            'BUG-02',
            'post',
            lambda empty, std: reverse('order-shipping-label', args=[empty.id]),
            {},
            500,
            'api/orders/<int:pk>/shipping-label/',
            'KeyError',
        ),
        (
            'BUG-03',
            'get',
            lambda empty, std: reverse('order-discount-summary', args=[empty.id]),
            None,
            500,
            'api/orders/<int:pk>/discount-summary/',
            'AttributeError',
        ),
        (
            'BUG-04',
            'get',
            lambda empty, std: reverse('product-list-create') + '?max_price=abc',
            None,
            500,
            'api/products/',
            'ValueError',
        ),
        (
            'BUG-05',
            'get',
            lambda empty, std: reverse('order-primary-item', args=[empty.id]),
            None,
            500,
            'api/orders/<int:pk>/primary-item/',
            'IndexError',
        ),
        (
            'BUG-06',
            'post',
            lambda empty, std: reverse('order-total', args=[std.id]),
            {'expedited_fee': 9.99},
            500,
            'api/orders/<int:pk>/total/',
            'TypeError',
        ),
        (
            'BUG-07',
            'get',
            lambda empty, std: reverse('product-stock', args=[999999]),
            None,
            500,
            'api/products/<int:pk>/stock/',
            'DoesNotExist',
        ),
        (
            'BUG-08',
            'get',
            lambda empty, std: reverse('discount-active'),
            None,
            500,
            'api/discounts/active/',
            'MultipleObjectsReturned',
        ),
        (
            'BUG-10',
            'post',
            lambda empty, std: reverse('order-charge', args=[std.id]),
            {'simulate_outage': True},
            503,
            'api/orders/<int:pk>/charge/',
            'PaymentGatewayUnavailable',
        ),
    ],
)
def test_bug_02_to_10_report_single_sanitized_incident(
    monkeypatch,
    bug_id,
    method,
    url_builder,
    body,
    expected_status,
    expected_route,
    expected_exception,
):
    call_command('seed_benchmark', stdout=StringIO())
    empty_order = Order.objects.get(metadata__seed_key='order-empty-no-discount')
    standard_order = Order.objects.get(
        metadata__seed_key='order-standard-no-discount'
    )
    test_key = 'bfl_pk_11223344_' + 'v' * 43

    server, thread, url, received = _start_capture_server(status_code=201)
    try:
        client_sdk = BFLClient(
            BFLConfig(
                url=url,
                api_key=test_key,
                enabled=True,
                timeout=2.0,
                delivery_mode='sync',
            )
        )
        monkeypatch.setattr(bfl_middleware, 'get_django_client', lambda: client_sdk)
        monkeypatch.setattr(bfl_drf, 'get_django_client', lambda: client_sdk)

        path = url_builder(empty_order, standard_order)
        sep = '&' if '?' in path else '?'
        path_with_secret = f'{path}{sep}token=query_secret_999'

        django_client = Client(raise_request_exception=False)
        extra = {
            'HTTP_COOKIE': 'sessionid=cookie_secret_888',
            'HTTP_AUTHORIZATION': 'Bearer header_secret_777',
            'HTTP_X_CUSTOM_SECRET': 'custom_secret_666',
        }
        if method == 'get':
            response = django_client.get(path_with_secret, **extra)
        else:
            response = django_client.post(
                path_with_secret,
                data=json.dumps(body),
                content_type='application/json',
                **extra,
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    assert response.status_code == expected_status, bug_id
    assert len(received) == 1, f'{bug_id} should report exactly once'
    payload = _assert_clean_payload(
        received[0],
        test_key,
        method.upper(),
        expected_route,
        expected_exception,
    )
    if bug_id == 'BUG-10':
        assert payload['exception_message'] == (
            'Payment gateway unavailable (api_key=[REDACTED]).'
        )


@pytest.mark.django_db(transaction=True)
def test_bug_09_reports_single_incident_and_rolls_back_batch(monkeypatch):
    call_command('seed_benchmark', stdout=StringIO())
    test_key = 'bfl_pk_11223344_' + 'r' * 43
    batch_body = {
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
    }

    server, thread, url, received = _start_capture_server(status_code=201)
    try:
        client_sdk = BFLClient(
            BFLConfig(
                url=url,
                api_key=test_key,
                enabled=True,
                timeout=2.0,
                delivery_mode='sync',
            )
        )
        monkeypatch.setattr(bfl_middleware, 'get_django_client', lambda: client_sdk)
        monkeypatch.setattr(bfl_drf, 'get_django_client', lambda: client_sdk)

        django_client = Client(raise_request_exception=False)
        response = django_client.post(
            reverse('product-bulk-register') + '?token=query_secret_999',
            data=json.dumps(batch_body),
            content_type='application/json',
            HTTP_COOKIE='sessionid=cookie_secret_888',
            HTTP_AUTHORIZATION='Bearer header_secret_777',
            HTTP_X_CUSTOM_SECRET='custom_secret_666',
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    assert response.status_code == 500
    assert len(received) == 1
    _assert_clean_payload(
        received[0],
        test_key,
        'POST',
        'api/products/bulk-register/',
        'IntegrityError',
    )
    assert not Product.objects.filter(sku='SKU-NEW-900').exists()
    assert Product.objects.count() == 4


@pytest.mark.django_db
def test_negative_controls_generate_zero_reports(monkeypatch):
    call_command('seed_benchmark', stdout=StringIO())
    test_key = 'bfl_pk_11223344_' + 'c' * 43

    server, thread, url, received = _start_capture_server(status_code=201)
    try:
        client_sdk = BFLClient(
            BFLConfig(
                url=url,
                api_key=test_key,
                enabled=True,
                timeout=2.0,
                delivery_mode='sync',
            )
        )
        monkeypatch.setattr(bfl_middleware, 'get_django_client', lambda: client_sdk)
        monkeypatch.setattr(bfl_drf, 'get_django_client', lambda: client_sdk)

        django_client = Client(raise_request_exception=False)
        ctrl_01 = django_client.get(reverse('product-list-create'))
        ctrl_02 = django_client.post(
            reverse('product-list-create'),
            data=json.dumps(
                {'sku': 'SKU-BAD', 'name': 'Bad', 'unit_price': '-10.00'}
            ),
            content_type='application/json',
        )
        ctrl_03 = django_client.get(reverse('product-detail', args=[999999]))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    assert ctrl_01.status_code == 200
    assert ctrl_02.status_code == 400
    assert ctrl_03.status_code == 404
    assert received == []
