from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import threading

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from shop_api.management.commands.bfl_verify_incident import classify_pytest_outcome


def _start_mock_bfl(incident_payload):
    seen = {'get': [], 'post': []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen['get'].append(self.path)
            if self.path == f"/api/project/incidents/{incident_payload['id']}/":
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(incident_payload).encode('utf-8'))
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0'))
            body = self.rfile.read(length)
            seen['post'].append((self.path, body.decode('utf-8')))
            self.send_response(201)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"id": 1, "result": "passed"}')

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, seen


def _approve_bug_01(tmp_path, store_path):
    inc = {
        'id': 3,
        'request_id': '1abb6626-5e69-4c31-96eb-559edc30b78d',
        'method': 'GET',
        'route': 'api/orders/<int:pk>/unit-average/',
        'exception_type': 'ZeroDivisionError',
    }
    dec = {
        'fixture_key': 'seed_empty_order',
        'expected_status': 200,
        'expected_json_template': {'order_id': '__CTX_ORDER_ID__', 'unit_average': None},
    }
    inc_file = tmp_path / 'inc3.json'
    dec_file = tmp_path / 'dec3.json'
    inc_file.write_text(json.dumps(inc), encoding='utf-8')
    dec_file.write_text(json.dumps(dec), encoding='utf-8')
    call_command(
        'review_bfl_test',
        '--incident-json',
        str(inc_file),
        '--decisions-json',
        str(dec_file),
        '--store',
        str(store_path),
        '--approve',
        stdout=StringIO(),
    )
    return inc


def test_classify_pytest_outcome_handles_tooling_failures_honestly():
    assert classify_pytest_outcome('reproduction', 2, 'ERROR collecting test.py')[0] == 'blocked'
    assert classify_pytest_outcome('reproduction', 1, 'ModuleNotFoundError: No module named foo')[0] == 'blocked'
    assert classify_pytest_outcome('reproduction', 1, 'ZeroDivisionError: float division by zero')[0] == 'passed'
    assert classify_pytest_outcome('reproduction', 0, '1 passed')[0] == 'failed'
    assert classify_pytest_outcome('fixed', 0, '1 passed')[0] == 'passed'
    assert classify_pytest_outcome('fixed', 1, 'ZeroDivisionError')[0] == 'failed'
    assert classify_pytest_outcome('reintroduced', 1, 'ZeroDivisionError')[0] == 'passed'


def test_bfl_verify_incident_end_to_end_never_uploads_source_code(tmp_path, settings):
    store_path = tmp_path / 'approved_contracts.json'
    out_dir = tmp_path / 'generated'
    inc = _approve_bug_01(tmp_path, store_path)
    test_key = 'bfl_pk_11223344_' + 'z' * 43

    server, thread, seen = _start_mock_bfl(inc)
    try:
        settings.BFL = {
            'url': f'http://127.0.0.1:{server.server_port}/api/ingest/incidents/',
            'api_key': test_key,
            'enabled': True,
            'timeout': 5.0,
            'delivery_mode': 'sync',
        }
        stdout = StringIO()
        call_command(
            'bfl_verify_incident',
            '--incident-id',
            '3',
            '--phase',
            'reproduction',
            '--store',
            str(store_path),
            '--out-dir',
            str(out_dir),
            stdout=stdout,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    assert len(seen['get']) == 1
    assert len(seen['post']) == 1
    post_path, raw_body = seen['post'][0]
    assert post_path == '/api/project/incidents/3/verifications/'

    # Prove NO generated test source, app source, or API key was sent to BFL.
    for forbidden in (test_key, 'def test_regression', 'APIClient', 'disable_bfl_reporting', 'OrderUnitAverageView'):
        assert forbidden not in raw_body

    payload = json.loads(raw_body)
    assert set(payload.keys()) == {
        'contract_id',
        'test_sha256',
        'generator_version',
        'phase',
        'result',
        'failure_category',
        'failure_summary',
    }
    assert payload['phase'] == 'reproduction'
    assert payload['result'] == 'passed'
    assert payload['failure_category'] == 'original_bug'
    assert len(payload['test_sha256']) == 64


def test_bfl_verify_incident_reports_missing_recipe_as_blocked(tmp_path, settings):
    empty_store = tmp_path / 'empty_approved.json'
    inc = {
        'id': 9,
        'request_id': '1abb6626-5e69-4c31-96eb-559edc30b78d',
        'method': 'GET',
        'route': 'api/unknown/',
        'exception_type': 'RuntimeError',
    }
    server, thread, seen = _start_mock_bfl(inc)
    try:
        settings.BFL = {
            'url': f'http://127.0.0.1:{server.server_port}/api/ingest/incidents/',
            'api_key': 'bfl_pk_11223344_' + 'm' * 43,
            'enabled': True,
            'timeout': 5.0,
            'delivery_mode': 'sync',
        }
        with pytest.raises(CommandError, match='No contract registered'):
            call_command(
                'bfl_verify_incident',
                '--incident-id',
                '9',
                '--store',
                str(empty_store),
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    assert len(seen['post']) == 1
    payload = json.loads(seen['post'][0][1])
    assert payload['result'] == 'blocked'
    assert payload['failure_category'] == 'missing_recipe'
