"""Portability and decoupling tests for host-agnostic regression_contracts core."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
import subprocess
import sys

import pytest

from regression_contracts.approved_store import (
    ApprovedStoreError,
    recipe_to_test_contract,
    validate_approved_recipe,
)
from regression_contracts.generator import (
    GeneratedTestValidationError,
    generate_test_for_incident,
    match_contract,
    validate_generated_test_code,
)
from regression_contracts.models import (
    ContractMatch,
    DEFAULT_WORKFLOW_CONFIG,
    TestContract,
    WorkflowConfig,
)
from regression_contracts.runtime import (
    build_synthetic_png_upload,
    disable_bfl_reporting,
)
from shop_api.management.commands.bfl_verify_incident import (
    _classify_tooling_marker,
    classify_pytest_outcome,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
REUSABLE_FILES = (
    REPO_ROOT / 'regression_contracts' / '__init__.py',
    REPO_ROOT / 'regression_contracts' / 'models.py',
    REPO_ROOT / 'regression_contracts' / 'runtime.py',
    REPO_ROOT / 'regression_contracts' / 'approved_store.py',
    REPO_ROOT / 'regression_contracts' / 'review_workflow.py',
    REPO_ROOT / 'regression_contracts' / 'generator.py',
    REPO_ROOT / 'shop_api' / 'management' / 'commands' / 'bfl_verify_incident.py',
)
FORBIDDEN_BENCHMARK_TOKENS = (
    'shop_api',
    'order-empty-no-discount',
    'order-standard-no-discount',
    'sku-new-900',
    'sku-kb-100',
    '__CTX_ORDER_ID__',
)


def test_reusable_modules_import_without_shop_api():
    """Fresh subprocess with shop_api blocked proves zero transitive dependency."""
    script = (
        "import sys\n"
        "class _BlockShopApi:\n"
        "    def find_spec(self, fullname, path, target=None):\n"
        "        if fullname == 'shop_api' or fullname.startswith('shop_api.'):\n"
        "            raise ImportError('shop_api is blocked in portability test')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockShopApi())\n"
        "import regression_contracts\n"
        "from regression_contracts import models, runtime, approved_store, review_workflow, generator\n"
        "assert 'shop_api' not in sys.modules\n"
        "assert 'regression_contracts.fixtures' not in sys.modules\n"
        "assert 'regression_contracts.registry' not in sys.modules\n"
        "print('OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, '-c', script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.strip() == 'OK'


def test_reusable_files_contain_no_hardcoded_benchmark_tokens():
    for path in REUSABLE_FILES:
        source = path.read_text(encoding='utf-8')
        for token in FORBIDDEN_BENCHMARK_TOKENS:
            assert token not in source, f'{token!r} found in {path.name}'


def test_non_db_multipart_png_recipe_validation_and_generation(monkeypatch):
    recipe = {
        'contract_id': 'upload-decompression-bomb',
        'match': {
            'method': 'POST',
            'route': 'api/products/bulk-register/',
            'exception_type': 'DecompressionBombError',
        },
        'url_name': 'product-bulk-register',
        'fixture_key': 'no_fixture',
        'requires_db': False,
        'uses_transaction': False,
        'request_method': 'post',
        'query_params': [],
        'json_body': None,
        'multipart_upload': {
            'field_name': 'image',
            'filename': 'synthetic.png',
            'kind': 'synthetic_png',
            'width': 2,
            'height': 2,
        },
        'pre_fix_exception_import': 'from PIL.Image import DecompressionBombError',
        'pre_fix_exception_name': 'DecompressionBombError',
        'expected_status': 400,
        'expected_json_template': None,
        'verify_no_partial_db': False,
        'absent_skus': [],
        'preserved_sku': None,
        'response_mode': 'exception',
        'forbidden_response_patterns': [],
        'provenance': {'fixture_key': 'developer_approved'},
    }

    normalized = validate_approved_recipe(recipe, workflow_config=DEFAULT_WORKFLOW_CONFIG)
    assert normalized['requires_db'] is False
    assert normalized['multipart_upload']['kind'] == 'synthetic_png'

    contract = recipe_to_test_contract(normalized, workflow_config=DEFAULT_WORKFLOW_CONFIG)
    key = ('POST', 'api/products/bulk-register/', 'DecompressionBombError')
    incident = {
        'id': 42,
        'request_id': '22222222-2222-4222-8222-222222222222',
        'method': 'POST',
        'route': 'api/products/bulk-register/',
        'exception_type': 'DecompressionBombError',
    }

    repro = generate_test_for_incident(
        incident,
        mode='reproduce',
        contracts={key: contract},
        workflow_config=DEFAULT_WORKFLOW_CONFIG,
    )
    reg = generate_test_for_incident(
        incident,
        mode='regression',
        contracts={key: contract},
        workflow_config=DEFAULT_WORKFLOW_CONFIG,
    )

    for gen in (repro, reg):
        ast.parse(gen.code)
        assert '@pytest.mark.django_db' not in gen.code
        assert '(settings)' not in gen.code
        assert 'disable_bfl_reporting()' in gen.code
        assert 'build_synthetic_png_upload(' in gen.code
        assert "format='multipart'" in gen.code
        assert 'shop_api' not in gen.code
        assert 'regression_contracts.fixtures' not in gen.code

    assert 'from PIL.Image import DecompressionBombError' in repro.code
    assert 'with pytest.raises(DecompressionBombError):' in repro.code
    assert 'from PIL.Image import DecompressionBombError' not in reg.code
    assert 'assert response.status_code == 400' in reg.code

    # AST validator must reject @pytest.mark.django_db and settings arg on non-DB contract.
    bad_with_db = reg.code.replace(
        'def test_regression_', '@pytest.mark.django_db\ndef test_regression_'
    )
    with pytest.raises(GeneratedTestValidationError, match='django_db'):
        validate_generated_test_code(bad_with_db, contract, 'regression')

    bad_with_settings = reg.code.replace('():', '(settings):')
    with pytest.raises(GeneratedTestValidationError, match='settings'):
        validate_generated_test_code(bad_with_settings, contract, 'regression')


def test_rejects_invalid_multipart_requires_db_and_exception_imports():
    base = {
        'contract_id': 'upload-check',
        'match': {
            'method': 'POST',
            'route': 'api/upload/',
            'exception_type': 'DecompressionBombError',
        },
        'url_name': 'upload-view',
        'fixture_key': 'no_fixture',
        'requires_db': False,
        'uses_transaction': False,
        'request_method': 'post',
        'query_params': [],
        'json_body': None,
        'multipart_upload': {
            'field_name': 'image',
            'filename': 'test.png',
            'kind': 'synthetic_png',
            'width': 2,
            'height': 2,
        },
        'pre_fix_exception_import': 'from PIL.Image import DecompressionBombError',
        'pre_fix_exception_name': 'DecompressionBombError',
        'expected_status': 400,
        'expected_json_template': None,
        'verify_no_partial_db': False,
        'absent_skus': [],
        'preserved_sku': None,
        'response_mode': 'exception',
        'forbidden_response_patterns': [],
        'provenance': {},
    }

    # Inconsistent non-DB combinations.
    for overrides in (
        {'uses_transaction': True},
        {'verify_no_partial_db': True},
        {'absent_skus': ['SKU-X']},
        {'preserved_sku': 'SKU-Y'},
        {'pre_fix_exception_import': 'from django.db import IntegrityError', 'pre_fix_exception_name': 'IntegrityError'},
    ):
        with pytest.raises(ApprovedStoreError):
            validate_approved_recipe({**base, **overrides})

    # Invalid multipart specs.
    for bad_upload in (
        {},
        {'field_name': 'image', 'filename': 'test.png', 'kind': 'raw_bytes', 'width': 2, 'height': 2},
        {'field_name': 'bad-name', 'filename': 'test.png', 'kind': 'synthetic_png', 'width': 2, 'height': 2},
        {'field_name': 'image', 'filename': '../evil.png', 'kind': 'synthetic_png', 'width': 2, 'height': 2},
        {'field_name': 'image', 'filename': 'test.jpg', 'kind': 'synthetic_png', 'width': 2, 'height': 2},
        {'field_name': 'image', 'filename': 'test.png', 'kind': 'synthetic_png', 'width': 0, 'height': 2},
        {'field_name': 'image', 'filename': 'test.png', 'kind': 'synthetic_png', 'width': 65, 'height': 2},
        {'field_name': 'image', 'filename': 'test.png', 'kind': 'synthetic_png', 'width': True, 'height': 2},
        {'field_name': 'image', 'filename': 'test.png', 'kind': 'synthetic_png', 'width': 2, 'height': 2, 'code': '1'},
    ):
        with pytest.raises(ApprovedStoreError):
            validate_approved_recipe({**base, 'multipart_upload': bad_upload})

    # Cannot combine multipart_upload with json_body or query_params or GET.
    with pytest.raises(ApprovedStoreError):
        validate_approved_recipe({**base, 'json_body': {'a': 1}})
    with pytest.raises(ApprovedStoreError):
        validate_approved_recipe({**base, 'request_method': 'get'})
    with pytest.raises(ApprovedStoreError):
        validate_approved_recipe({**base, 'query_params': [['a', '1']]})

    # Disallowed exception imports (including non-allowlisted PIL.Image symbols).
    for bad_import, bad_name in (
        ('from PIL.Image import open', 'open'),
        ('from PIL.Image import DecompressionBombError', 'ValueError'),
        ('from PIL import Image', 'Image'),
        ('from os import system', 'system'),
        ('from django.db import IntegrityError', 'OperationalError'),
    ):
        with pytest.raises(ApprovedStoreError):
            validate_approved_recipe(
                {**base, 'pre_fix_exception_import': bad_import, 'pre_fix_exception_name': bad_name}
            )


def test_build_synthetic_png_upload_and_disable_bfl_no_fixture_arg():
    upload = build_synthetic_png_upload(filename='sample.png', width=2, height=2)
    assert upload.name == 'sample.png'
    assert upload.content_type == 'image/png'
    assert upload.read(8) == b'\x89PNG\r\n\x1a\n'

    with pytest.raises(ValueError):
        build_synthetic_png_upload(filename='../bad.png', width=2, height=2)
    with pytest.raises(ValueError):
        build_synthetic_png_upload(filename='ok.png', width=128, height=2)

    from django.conf import settings as django_settings

    original = getattr(django_settings, 'BFL', None)
    had_attr = hasattr(django_settings, 'BFL')
    try:
        disable_bfl_reporting()
        assert django_settings.BFL['enabled'] is False
    finally:
        if had_attr:
            django_settings.BFL = original
        elif hasattr(django_settings, 'BFL'):
            delattr(django_settings, 'BFL')


def test_verifier_has_no_implicit_benchmark_markers():
    assert _classify_tooling_marker('Expected order-empty-no-discount to exist') is None
    assert _classify_tooling_marker('Expected SKU-NEW-900 to be absent') is None
    assert (
        _classify_tooling_marker(
            'Expected order-empty-no-discount to exist',
            extra_fixture_markers=('expected order-empty-no-discount',),
        )
        == 'fixture_error'
    )
    res, cat, _ = classify_pytest_outcome(
        'reintroduced',
        1,
        'Expected SKU-NEW-900 to be absent',
        generator_mode='regression',
        expected_exception='IntegrityError',
        extra_fixture_markers=('expected sku-new-900',),
        junit_xml=(
            '<testsuites><testsuite><testcase name="t">'
            '<failure message="AssertionError: Expected SKU-NEW-900 to be absent">x</failure>'
            '</testcase></testsuite></testsuites>'
        ),
    )
    assert (res, cat) == ('blocked', 'fixture_error')


def test_generator_requires_rollback_hook_for_verify_no_partial_db():
    contract = TestContract(
        contract_id='rollback-missing-hook',
        match=ContractMatch('POST', 'api/products/bulk-register/', 'IntegrityError'),
        url_name='product-bulk-register',
        fixture_key='no_fixture',
        uses_transaction=True,
        request_method='post',
        query_params=(),
        json_body={'products': []},
        pre_fix_exception_import='from django.db import IntegrityError',
        pre_fix_exception_name='IntegrityError',
        expected_status=400,
        expected_json_template=None,
        verify_no_partial_db=True,
        absent_skus=('SKU-X',),
        preserved_sku=None,
    )
    inc = {
        'id': 1,
        'request_id': '33333333-3333-4333-8333-333333333333',
        'method': 'POST',
        'route': 'api/products/bulk-register/',
        'exception_type': 'IntegrityError',
    }
    with pytest.raises(GeneratedTestValidationError, match='rollback_import'):
        generate_test_for_incident(
            inc,
            mode='regression',
            contracts={('POST', 'api/products/bulk-register/', 'IntegrityError'): contract},
            workflow_config=DEFAULT_WORKFLOW_CONFIG,
        )
