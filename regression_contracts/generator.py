"""Deterministic matcher, code generator, and AST/URL validator for contracts."""

import ast
from dataclasses import dataclass
import pprint
import re
from typing import Any
import uuid

from django.urls import URLPattern, URLResolver, get_resolver

from .fixtures import FIXTURE_BUILDERS
from .registry import CONTRACT_BY_KEY, TestContract

SUPPORTED_MODES = frozenset({'reproduce', 'regression'})
SUPPORTED_RESPONSE_MODES = frozenset({'exception', 'drf_response'})
ALLOWED_INCIDENT_KEYS = frozenset(
    {'id', 'request_id', 'method', 'route', 'exception_type'}
)

_SAFE_IDENT_RE = re.compile(r'[^a-z0-9]+')
_CONTROL_CHARS_RE = re.compile(r'[\x00-\x1f\x7f]+')
_FORBIDDEN_CALL_NAMES = frozenset({'eval', 'exec', 'compile', '__import__'})
_FORBIDDEN_ATTR_CALLS = frozenset({('os', 'system'), ('subprocess', 'run'), ('subprocess', 'Popen')})


class InvalidIncidentMetadataError(ValueError):
    """Raised when input incident metadata is malformed or incomplete."""


class ContractNotFoundError(LookupError):
    """Raised when no application-owned contract matches the incident."""


class GeneratedTestValidationError(ValueError):
    """Raised when generated pytest code fails AST or structural checks."""


@dataclass(frozen=True)
class GeneratedTest:
    filename: str
    code: str
    contract_id: str
    mode: str


def normalize_route(raw_route):
    return str(raw_route or '').strip().lstrip('/')


def _slugify(value, fallback='unknown', max_length=48):
    cleaned = _SAFE_IDENT_RE.sub('_', str(value or '').lower()).strip('_')
    return (cleaned or fallback)[:max_length].strip('_') or fallback


def _safe_comment_repr(value, max_length=120):
    single_line = _CONTROL_CHARS_RE.sub(' ', str(value or ''))
    return repr(single_line[:max_length])


def _normalize_incident_id(raw_value):
    if raw_value is None:
        return None
    if isinstance(raw_value, int) and not isinstance(raw_value, bool) and raw_value >= 0:
        return raw_value
    raise InvalidIncidentMetadataError('Incident id must be a non-negative integer or null.')


def _normalize_request_id(raw_value):
    if raw_value is None:
        return None
    if isinstance(raw_value, uuid.UUID):
        return str(raw_value)
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if not stripped:
            return None
        try:
            return str(uuid.UUID(stripped))
        except ValueError as exc:
            raise InvalidIncidentMetadataError('request_id must be a valid UUID or null.') from exc
    raise InvalidIncidentMetadataError('request_id must be a valid UUID string or null.')


def validate_incident_metadata(incident):
    """Validate and normalize minimal BFL incident metadata."""
    if not isinstance(incident, dict):
        raise InvalidIncidentMetadataError('Incident metadata must be a JSON object.')
    for required in ('method', 'route', 'exception_type'):
        val = incident.get(required)
        if not isinstance(val, str) or not val.strip():
            raise InvalidIncidentMetadataError(f'{required} must be a non-empty string.')

    return {
        'id': _normalize_incident_id(incident.get('id')),
        'request_id': _normalize_request_id(incident.get('request_id')),
        'method': incident['method'].strip().upper(),
        'route': normalize_route(incident['route']),
        'exception_type': incident['exception_type'].strip(),
    }


def match_contract(incident, contracts=None):
    """Deterministically match validated incident metadata to one contract."""
    normalized = validate_incident_metadata(incident)
    key = (normalized['method'], normalized['route'], normalized['exception_type'])
    contract_map = CONTRACT_BY_KEY if contracts is None else contracts
    contract = contract_map.get(key)
    if contract is None:
        raise ContractNotFoundError(
            f"No contract registered for {key[0]} {key[1]} ({key[2]}). "
            "Fall back to BFL's conservative draft generator."
        )
    return contract, normalized


def find_route_template_by_name(url_name, patterns=None, prefix=''):
    """Resolve a Django URL name to its canonical route template string."""
    if patterns is None:
        patterns = get_resolver().url_patterns
    for entry in patterns:
        if isinstance(entry, URLPattern):
            if entry.name == url_name:
                return f'{prefix}{entry.pattern}'.lstrip('/')
        elif isinstance(entry, URLResolver):
            found = find_route_template_by_name(
                url_name,
                patterns=entry.url_patterns,
                prefix=f'{prefix}{entry.pattern}',
            )
            if found is not None:
                return found
    return None


def verify_contract_url(contract: TestContract):
    """Ensure the contract's url_name still exists and matches its route template."""
    actual_route = find_route_template_by_name(contract.url_name)
    if actual_route is None:
        raise GeneratedTestValidationError(
            f"URL name '{contract.url_name}' does not exist in Django URLconf."
        )
    expected_route = normalize_route(contract.match.route)
    if normalize_route(actual_route) != expected_route:
        raise GeneratedTestValidationError(
            f"Contract '{contract.contract_id}' route drift: expected "
            f"'{expected_route}', got '{actual_route}'."
        )


def _render_expected_json(template: dict[str, Any]) -> str:
    items = []
    for key, value in template.items():
        if value == '__CTX_ORDER_ID__':
            rendered_value = "ctx['order_id']"
        else:
            rendered_value = repr(value)
        items.append(f'        {key!r}: {rendered_value},')
    return '{\n' + '\n'.join(items) + '\n    }'


def _render_test_code(contract: TestContract, incident: dict[str, Any], mode: str) -> str:
    incident_id = incident['id']
    id_slug = str(incident_id) if incident_id is not None else 'unpersisted'
    contract_slug = _slugify(contract.contract_id, fallback='contract')
    func_name = f'test_{mode}_incident_{id_slug}_{contract_slug}'
    decorator = (
        '@pytest.mark.django_db(transaction=True)'
        if contract.uses_transaction
        else '@pytest.mark.django_db'
    )

    imports = []
    if contract.forbidden_response_patterns:
        imports.append('import re')
    imports.append('import pytest')
    if mode == 'reproduce' and contract.response_mode == 'exception' and contract.pre_fix_exception_import:
        imports.append(contract.pre_fix_exception_import)
    imports.extend(
        [
            'from django.urls import reverse',
            'from rest_framework.test import APIClient',
            '',
            'from regression_contracts.fixtures import disable_bfl_reporting, run_fixture',
        ]
    )
    if contract.verify_no_partial_db:
        imports.append('from shop_api.models import Product')

    lines = [
        '# Generated by bfl-benchmark-app regression contract generator.',
        f'# Mode: {mode} | Contract: {contract.contract_id}',
        f'# Incident ID: {incident_id if incident_id is not None else "unknown"}',
        f'# Request ID: {_safe_comment_repr(incident["request_id"] or "not recorded")}',
        '',
        *imports,
        '',
        '',
        decorator,
        f'def {func_name}(settings):',
        '    disable_bfl_reporting(settings)',
        f'    ctx = run_fixture({contract.fixture_key!r})',
        '    client = APIClient()',
        f"    url = reverse({contract.url_name!r}, kwargs=ctx['path_kwargs'])",
    ]

    if contract.json_body is not None:
        formatted_body = pprint.pformat(contract.json_body, indent=4, width=88, sort_dicts=False)
        indented_body = '\n'.join(
            f'    {line}' if idx > 0 else line
            for idx, line in enumerate(formatted_body.splitlines())
        )
        lines.append(f'    payload = {indented_body}')
        call_expr = f"client.{contract.request_method}(url, payload, format='json')"
    else:
        call_expr = f'client.{contract.request_method}(url)'

    lines.append('')
    if contract.response_mode == 'drf_response':
        lines.extend(
            [
                f'    response = {call_expr}',
                '',
                f'    assert response.status_code == {contract.expected_status}',
                '    assert response.data',
            ]
        )
        for pattern in contract.forbidden_response_patterns:
            if mode == 'reproduce':
                lines.append(f'    assert re.search({pattern!r}, str(response.data))')
            else:
                lines.append(f'    assert not re.search({pattern!r}, str(response.data))')
    elif mode == 'reproduce':
        lines.extend(
            [
                f'    with pytest.raises({contract.pre_fix_exception_name}):',
                f'        {call_expr}',
            ]
        )
    else:
        lines.extend(
            [
                f'    response = {call_expr}',
                '',
                f'    assert response.status_code == {contract.expected_status}',
            ]
        )
        if contract.expected_json_template is not None:
            rendered_json = _render_expected_json(contract.expected_json_template)
            lines.append(f'    assert response.data == {rendered_json}')
        else:
            lines.append('    assert response.data')

    if contract.verify_no_partial_db:
        lines.append('')
        for sku in contract.absent_skus:
            lines.append(f'    assert not Product.objects.filter(sku={sku!r}).exists()')
        lines.append("    assert Product.objects.count() == ctx['before_count']")
        if contract.preserved_sku:
            lines.extend(
                [
                    "    preserved = Product.objects.values('name', 'unit_price', 'stock_quantity').get(",
                    f'        sku={contract.preserved_sku!r}',
                    '    )',
                    "    assert preserved == ctx['preserved_snapshot']",
                ]
            )

    lines.append('')
    return '\n'.join(lines)


def _is_django_db_marker(decorator, expect_transaction: bool) -> bool:
    if isinstance(decorator, ast.Attribute):
        # @pytest.mark.django_db
        return (
            not expect_transaction
            and decorator.attr == 'django_db'
            and isinstance(decorator.value, ast.Attribute)
            and decorator.value.attr == 'mark'
            and isinstance(decorator.value.value, ast.Name)
            and decorator.value.value.id == 'pytest'
        )
    if isinstance(decorator, ast.Call):
        func = decorator.func
        is_mark = (
            isinstance(func, ast.Attribute)
            and func.attr == 'django_db'
            and isinstance(func.value, ast.Attribute)
            and func.value.attr == 'mark'
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id == 'pytest'
        )
        if not is_mark:
            return False
        tx_value = False
        for kw in decorator.keywords:
            if kw.arg == 'transaction' and isinstance(kw.value, ast.Constant):
                tx_value = bool(kw.value.value)
        return tx_value is expect_transaction
    return False


def validate_generated_test_code(code: str, contract: TestContract, mode: str):
    """Validate syntax, decorators, assertions, safety gates, and forbidden calls."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise GeneratedTestValidationError(f'Generated code failed ast.parse: {exc}') from exc

    test_funcs = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name.startswith('test_')
    ]
    if len(test_funcs) != 1:
        raise GeneratedTestValidationError('Generated code must define exactly one test function.')
    func = test_funcs[0]

    if not any(
        _is_django_db_marker(dec, contract.uses_transaction)
        for dec in func.decorator_list
    ):
        raise GeneratedTestValidationError(
            'Generated test is missing the required @pytest.mark.django_db decorator.'
        )

    has_disable_bfl = False
    has_assert = False
    has_raises = False
    has_pattern_search = False
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            has_assert = True
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id in _FORBIDDEN_CALL_NAMES:
                    raise GeneratedTestValidationError(
                        f'Forbidden call detected in generated test: {node.func.id}'
                    )
                if node.func.id == 'disable_bfl_reporting':
                    has_disable_bfl = True
            elif isinstance(node.func, ast.Attribute):
                if isinstance(node.func.value, ast.Name):
                    pair = (node.func.value.id, node.func.attr)
                    if pair in _FORBIDDEN_ATTR_CALLS:
                        raise GeneratedTestValidationError(
                            f'Forbidden call detected in generated test: {pair[0]}.{pair[1]}'
                        )
                    if pair == ('pytest', 'skip'):
                        raise GeneratedTestValidationError(
                            'Generated concrete test must not contain pytest.skip().'
                        )
                    if pair == ('pytest', 'raises'):
                        has_raises = True
                    if pair == ('re', 'search'):
                        has_pattern_search = True

    if not has_disable_bfl:
        raise GeneratedTestValidationError(
            'Generated test must call disable_bfl_reporting(settings).'
        )
    if contract.response_mode == 'drf_response':
        if not has_assert:
            raise GeneratedTestValidationError(
                'DRF-response test must contain at least one assert statement.'
            )
        if contract.forbidden_response_patterns and not has_pattern_search:
            raise GeneratedTestValidationError(
                'DRF-response test must check forbidden_response_patterns with re.search().'
            )
    elif mode == 'reproduce' and not has_raises:
        raise GeneratedTestValidationError(
            'Reproduce-mode test must assert the expected exception with pytest.raises().'
        )
    elif mode == 'regression' and not has_assert:
        raise GeneratedTestValidationError(
            'Regression-mode test must contain at least one assert statement.'
        )


def generate_test_for_incident(
    incident: dict[str, Any],
    mode: str = 'regression',
    contracts: dict[tuple[str, str, str], TestContract] | None = None,
) -> GeneratedTest:
    """Match an incident to a declarative contract and emit a validated pytest file."""
    if mode not in SUPPORTED_MODES:
        raise ValueError(f"Mode must be one of {sorted(SUPPORTED_MODES)}.")

    contract, normalized = match_contract(incident, contracts=contracts)
    if contract.response_mode not in SUPPORTED_RESPONSE_MODES:
        raise GeneratedTestValidationError(
            f"Unsupported response_mode '{contract.response_mode}' on contract '{contract.contract_id}'."
        )
    if contract.response_mode == 'drf_response':
        if not contract.forbidden_response_patterns:
            raise GeneratedTestValidationError(
                f"DRF-response contract '{contract.contract_id}' must define at least one forbidden_response_pattern."
            )
        for pattern in contract.forbidden_response_patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise GeneratedTestValidationError(
                    f"Invalid forbidden_response_pattern on contract '{contract.contract_id}': {exc}"
                ) from exc
    if contract.fixture_key not in FIXTURE_BUILDERS:
        raise GeneratedTestValidationError(
            f"Unknown fixture key '{contract.fixture_key}' on contract '{contract.contract_id}'."
        )
    verify_contract_url(contract)

    code = _render_test_code(contract, normalized, mode)
    validate_generated_test_code(code, contract, mode)

    id_slug = str(normalized['id']) if normalized['id'] is not None else 'unpersisted'
    contract_slug = _slugify(contract.contract_id, fallback='contract')
    filename = f'test_incident_{id_slug}_{contract_slug}_{mode}.py'
    return GeneratedTest(
        filename=filename,
        code=code,
        contract_id=contract.contract_id,
        mode=mode,
    )
