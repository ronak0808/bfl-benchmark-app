from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import subprocess
import sys
import threading

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from shop_api.management.commands import bfl_verify_incident as verify_cmd
from shop_api.management.commands.bfl_verify_incident import (
    classify_pytest_outcome,
    parse_junit_result,
)

BUG_10_PATTERN = r'(?i)\bapi_key\s*=\s*(?!\[REDACTED\](?![A-Za-z0-9_]))\S+'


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


def _run_real_snippet_pytest(tmp_path, code):
    test_file = tmp_path / 'test_case.py'
    xml_file = tmp_path / 'junit.xml'
    test_file.write_text(code, encoding='utf-8')
    proc = subprocess.run(
        [
            sys.executable,
            '-m',
            'pytest',
            '-v',
            '--tb=short',
            f'--junitxml={xml_file}',
            str(test_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    junit_xml = xml_file.read_text(encoding='utf-8') if xml_file.is_file() else None
    return proc.returncode, (proc.stdout + '\n' + proc.stderr).strip(), junit_xml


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


def _approve_bug_10(tmp_path, store_path):
    inc = {
        'id': 12,
        'request_id': 'b1f3ec49-03fc-4b05-89d2-aaf776181161',
        'method': 'POST',
        'route': 'api/orders/<int:pk>/charge/',
        'exception_type': 'PaymentGatewayUnavailable',
    }
    dec = {
        'fixture_key': 'seed_standard_order',
        'expected_status': 503,
        'json_body': {'simulate_outage': True},
        'credential_redaction_policy': 'replace_with_redacted',
    }
    inc_file = tmp_path / 'inc12.json'
    dec_file = tmp_path / 'dec12.json'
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


def _run_verify_with_mock_bfl(tmp_path, settings, inc, store_path, out_dir, *, phase='reproduction'):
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
        call_command(
            'bfl_verify_incident',
            '--incident-id',
            str(inc['id']),
            '--phase',
            phase,
            '--store',
            str(store_path),
            '--out-dir',
            str(out_dir),
            stdout=StringIO(),
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
    return test_key, seen


@pytest.mark.parametrize(
    'snippet,expected_result,expected_category',
    [
        # 1. Expected exception genuinely raised.
        ('def test_x():\n    1 / 0\n', 'passed', 'original_bug'),
        # 2. RuntimeError message mentioning the expected exception.
        (
            'def test_x():\n    raise RuntimeError("wrapped ZeroDivisionError: foo")\n',
            'failed',
            'unexpected_exception',
        ),
        # 3. Captured log containing the expected exception name.
        (
            'import logging\n'
            'def test_x():\n'
            '    logging.error("ZeroDivisionError: already handled")\n'
            '    assert 404 == 200\n',
            'failed',
            'assertion_failure',
        ),
        # 4. Captured stdout containing the expected exception name.
        (
            'def test_x():\n'
            '    print("ZeroDivisionError: not the real error")\n'
            '    assert 404 == 200\n',
            'failed',
            'assertion_failure',
        ),
        # 5. Unrelated HTTP 404 assertion.
        ('def test_x():\n    assert 404 == 200\n', 'failed', 'assertion_failure'),
        # 6. Unrelated KeyError.
        ("def test_x():\n    raise KeyError('unexpected')\n", 'failed', 'unexpected_exception'),
    ],
)
def test_reintroduced_exception_matching_uses_real_junit_xml(
    tmp_path, snippet, expected_result, expected_category
):
    code, output, junit_xml = _run_real_snippet_pytest(tmp_path, snippet)
    result, category, _summary = classify_pytest_outcome(
        'reintroduced',
        code,
        output,
        generator_mode='regression',
        response_mode='exception',
        expected_exception='ZeroDivisionError',
        junit_xml=junit_xml,
    )
    assert result == expected_result
    assert category == expected_category


def test_reintroduced_drf_matching_uses_real_junit_xml(tmp_path):
    # 7. DRF regex evaluation error must NOT count as reintroduced leak.
    code, output, junit_xml = _run_real_snippet_pytest(
        tmp_path,
        "import re\ndef test_x():\n    assert not re.search('[invalid', 'x')\n",
    )
    result, category, _ = classify_pytest_outcome(
        'reintroduced',
        code,
        output,
        generator_mode='regression',
        response_mode='drf_response',
        junit_xml=junit_xml,
        forbidden_patterns=(BUG_10_PATTERN,),
    )
    assert result == 'failed'
    assert category == 'unexpected_exception'

    # Unrelated re.search() assertion with a different pattern must NOT pass.
    code_other, output_other, xml_other = _run_real_snippet_pytest(
        tmp_path,
        "import re\ndef test_x():\n    assert not re.search('unrelated', 'unrelated')\n",
    )
    res_other, cat_other, _ = classify_pytest_outcome(
        'reintroduced',
        code_other,
        output_other,
        generator_mode='regression',
        response_mode='drf_response',
        junit_xml=xml_other,
        forbidden_patterns=(BUG_10_PATTERN,),
    )
    assert res_other == 'failed'
    assert cat_other == 'assertion_failure'

    # 8. Expected DRF forbidden-pattern assertion passes.
    leak_snippet = (
        'import re\n'
        'def test_x():\n'
        "    data = \"{'detail': 'api_key=sk_test_example_0000'}\"\n"
        f'    assert not re.search({BUG_10_PATTERN!r}, data)\n'
    )
    code_ok, output_ok, xml_ok = _run_real_snippet_pytest(tmp_path, leak_snippet)
    res_ok, cat_ok, _ = classify_pytest_outcome(
        'reintroduced',
        code_ok,
        output_ok,
        generator_mode='regression',
        response_mode='drf_response',
        junit_xml=xml_ok,
        forbidden_patterns=(BUG_10_PATTERN,),
    )
    assert res_ok == 'passed'
    assert cat_ok == 'original_bug'


def test_reintroduced_handles_tooling_missing_and_malformed_junit_xml(tmp_path):
    # 9. Pytest/import/tooling failure (exit 2).
    code_imp, out_imp, xml_imp = _run_real_snippet_pytest(
        tmp_path, 'import nonexistent_package_xyz_123\ndef test_x(): pass\n'
    )
    res_imp, cat_imp, _ = classify_pytest_outcome(
        'reintroduced',
        code_imp,
        out_imp,
        generator_mode='regression',
        response_mode='exception',
        expected_exception='ZeroDivisionError',
        junit_xml=xml_imp,
    )
    assert res_imp == 'blocked'
    assert cat_imp in {'import_error', 'dependency_error', 'tooling_error'}

    # 10. Missing and malformed JUnit XML never pass.
    for bad_xml in (None, '', '<not-valid-xml', '<testsuites></testsuites>', '<other/>'):
        if bad_xml is not None:
            parsed = parse_junit_result(bad_xml)
            assert parsed['valid'] is False
        res_bad, cat_bad, _ = classify_pytest_outcome(
            'reintroduced',
            1,
            'ZeroDivisionError: fake text output',
            generator_mode='regression',
            response_mode='exception',
            expected_exception='ZeroDivisionError',
            junit_xml=bad_xml,
        )
        assert res_bad == 'blocked'
        assert cat_bad == 'tooling_error'


def test_bfl_verify_incident_reproduction_and_reintroduced_real_cli(tmp_path, settings):
    store_path = tmp_path / 'approved_contracts.json'
    out_dir = tmp_path / 'generated'
    inc = _approve_bug_01(tmp_path, store_path)

    # Real reproduction run (mode=reproduce, real pytest against BUG-01).
    test_key, seen = _run_verify_with_mock_bfl(
        tmp_path, settings, inc, store_path, out_dir, phase='reproduction'
    )
    gen_repro = list(out_dir.glob('*_reproduce.py'))
    assert len(gen_repro) == 1
    assert 'with pytest.raises(ZeroDivisionError):' in gen_repro[0].read_text(encoding='utf-8')
    payload = json.loads(seen['post'][0][1])
    assert payload['phase'] == 'reproduction'
    assert payload['result'] == 'passed'
    assert payload['failure_category'] == 'original_bug'
    for forbidden in (test_key, 'def test_reproduce', 'OrderUnitAverageView'):
        assert forbidden not in seen['post'][0][1]

    # Real reintroduced run (mode=regression, real pytest + real JUnit XML against BUG-01).
    _key2, seen2 = _run_verify_with_mock_bfl(
        tmp_path, settings, inc, store_path, out_dir, phase='reintroduced'
    )
    payload2 = json.loads(seen2['post'][0][1])
    assert payload2['phase'] == 'reintroduced'
    assert payload2['result'] == 'passed'
    assert payload2['failure_category'] == 'original_bug'


def test_bfl_verify_incident_bug_10_reproduction_and_reintroduced_real_cli(tmp_path, settings):
    store_path = tmp_path / 'approved_contracts.json'
    out_dir = tmp_path / 'generated'
    inc = _approve_bug_10(tmp_path, store_path)

    _k1, seen1 = _run_verify_with_mock_bfl(
        tmp_path, settings, inc, store_path, out_dir, phase='reproduction'
    )
    p1 = json.loads(seen1['post'][0][1])
    assert p1['phase'] == 'reproduction'
    assert p1['result'] == 'passed'
    assert p1['failure_category'] == 'original_bug'

    _k2, seen2 = _run_verify_with_mock_bfl(
        tmp_path, settings, inc, store_path, out_dir, phase='reintroduced'
    )
    p2 = json.loads(seen2['post'][0][1])
    assert p2['phase'] == 'reintroduced'
    assert p2['result'] == 'passed'
    assert p2['failure_category'] == 'original_bug'
    assert 'sk_test_fake_0000_not_real' not in seen2['post'][0][1]


@pytest.mark.parametrize(
    'fake_exit,fake_output,fake_xml,expected_result,expected_category',
    [
        (1, 'E   assert 404 == 200', None, 'failed', 'assertion_failure'),
        (1, "E   KeyError: 'unexpected'", None, 'failed', 'unexpected_exception'),
        (2, 'ERROR collecting test.py\nImportError: boom', None, 'blocked', 'import_error'),
    ],
)
def test_bfl_verify_incident_reproduction_rejects_unrelated_failures(
    tmp_path, settings, monkeypatch, fake_exit, fake_output, fake_xml, expected_result, expected_category
):
    store_path = tmp_path / 'approved_contracts.json'
    out_dir = tmp_path / 'generated'
    inc = _approve_bug_01(tmp_path, store_path)

    monkeypatch.setattr(
        verify_cmd,
        '_run_local_pytest',
        lambda _path, timeout_seconds=60: (fake_exit, fake_output, fake_xml),
    )

    _key, seen = _run_verify_with_mock_bfl(
        tmp_path, settings, inc, store_path, out_dir, phase='reproduction'
    )
    payload = json.loads(seen['post'][0][1])
    assert payload['result'] == expected_result
    assert payload['failure_category'] == expected_category


@pytest.mark.parametrize('bad_expected_exc', ['', 'KeyError'])
def test_bfl_verify_incident_fails_safely_on_missing_or_mismatched_expected_exception(
    tmp_path, settings, bad_expected_exc
):
    store_path = tmp_path / 'approved_contracts.json'
    out_dir = tmp_path / 'generated'
    inc = _approve_bug_01(tmp_path, store_path)

    data = json.loads(store_path.read_text(encoding='utf-8'))
    data['contracts'][0]['pre_fix_exception_name'] = bad_expected_exc
    store_path.write_text(json.dumps(data), encoding='utf-8')

    server, thread, seen = _start_mock_bfl(inc)
    try:
        settings.BFL = {
            'url': f'http://127.0.0.1:{server.server_port}/api/ingest/incidents/',
            'api_key': 'bfl_pk_11223344_' + 'x' * 43,
            'enabled': True,
            'timeout': 5.0,
            'delivery_mode': 'sync',
        }
        with pytest.raises(CommandError, match='missing or does not match'):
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
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    assert len(seen['post']) == 1
    payload = json.loads(seen['post'][0][1])
    assert payload['result'] == 'blocked'
    assert payload['failure_category'] == 'config_error'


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
