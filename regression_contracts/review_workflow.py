"""Review and approval helpers turning Stage 3 drafts into validated JSON recipes.

Never hardcodes benchmark contract definitions, never auto-approves recipes, and
surfaces reusable project-level policies only when directly applicable.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .approved_store import (
    ALLOWED_POLICIES,
    ApprovedStoreError,
    recipe_to_test_contract,
    validate_approved_recipe,
)
from .fixtures import FIXTURE_BUILDERS
from .generator import generate_test_for_incident

_SLUG_CLEAN_RE = re.compile(r'[^a-z0-9]+')
_ALLOWED_DECISION_KEYS = frozenset(
    {
        'contract_id',
        'fixture_key',
        'expected_status',
        'expected_json_template',
        'json_body',
        'query_params',
        'uses_transaction',
        'pre_fix_exception_import',
        'pre_fix_exception_name',
        'verify_no_partial_db',
        'absent_skus',
        'preserved_sku',
        'forbidden_response_patterns',
        'rollback_policy',
        'credential_redaction_policy',
        'missing_field_policy',
        'db_isolation_policy',
    }
)
_POLICY_TO_STATUS = {
    'return_400': 400,
    'return_422': 422,
}
_STRIP_OR_REDACTED_PATTERNS = {
    'strip_credential': r'(?i)\bapi_key\s*=\s*\S+',
    'replace_with_redacted': r'(?i)\bapi_key\s*=\s*(?!\[REDACTED\](?![A-Za-z0-9_]))\S+',
}


def suggest_contract_id(draft: dict[str, Any]) -> str:
    url_name = str(draft['endpoint']['url_name']['value'] or 'endpoint').lower()
    exc_type = str(draft['incident']['exception_type']).lower()
    raw = f'{url_name}-{exc_type}'
    slug = _SLUG_CLEAN_RE.sub('-', raw).strip('-')[:80].strip('-')
    return slug or 'approved-contract'


def get_applicable_policies(
    draft: dict[str, Any],
    existing_policies: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return ONLY previously approved project policies directly applicable to this draft."""
    if not existing_policies:
        return {}
    applicable: dict[str, str] = {}
    decision_fields = {item['field'] for item in draft.get('needs_decision', ())}
    exc_type = draft.get('incident', {}).get('exception_type')
    json_accesses = draft.get('failure_evidence', {}).get('json_field_accesses', {}).get('value') or []
    uses_atomic = bool(
        draft.get('reproduction_proposal', {}).get('uses_transaction', {}).get('value')
    )

    if 'rollback_policy' in decision_fields and 'duplicate_record_policy' in existing_policies:
        applicable['duplicate_record_policy'] = existing_policies['duplicate_record_policy']
    if (
        'credential_redaction_policy' in decision_fields
        and 'credential_redaction_policy' in existing_policies
    ):
        applicable['credential_redaction_policy'] = existing_policies[
            'credential_redaction_policy'
        ]
    if exc_type == 'KeyError' and json_accesses and 'missing_field_policy' in existing_policies:
        applicable['missing_field_policy'] = existing_policies['missing_field_policy']
    if uses_atomic and 'db_isolation_policy' in existing_policies:
        applicable['db_isolation_policy'] = existing_policies['db_isolation_policy']
    return applicable


def assemble_approved_recipe(
    draft: dict[str, Any],
    decisions: dict[str, Any],
    *,
    existing_policies: dict[str, str] | None = None,
    use_policies: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Combine a matched Stage 3 draft and explicit developer decisions into a recipe.

    Returns ``(validated_recipe, policies_to_persist)``. Validates that the
    resulting recipe compiles through the existing deterministic generator in
    both ``reproduce`` and ``regression`` modes without writing files.
    """
    if not draft.get('match', {}).get('matched'):
        raise ApprovedStoreError('Cannot approve a draft that did not uniquely match an endpoint.')
    if not isinstance(decisions, dict):
        raise ApprovedStoreError('Decisions payload must be a JSON object.')
    unknown = set(decisions.keys()) - _ALLOWED_DECISION_KEYS
    if unknown:
        raise ApprovedStoreError(f'Unexpected decision field(s): {sorted(unknown)}.')

    applicable = get_applicable_policies(draft, existing_policies) if use_policies else {}

    ep = draft['endpoint']
    inc = draft['incident']
    repro = draft['reproduction_proposal']
    reg = draft['regression_proposal']
    provenance: dict[str, str] = {}

    url_name = ep['url_name']['value']
    provenance['url_name'] = ep['url_name']['status']
    request_method = str(ep['method']['value']).lower()
    provenance['request_method'] = ep['method']['status']
    response_mode = repro['response_mode']['value']
    provenance['response_mode'] = repro['response_mode']['status']

    contract_id = decisions.get('contract_id') or suggest_contract_id(draft)
    provenance['contract_id'] = 'developer_approved' if 'contract_id' in decisions else 'inferred'

    if 'fixture_key' not in decisions:
        raise ApprovedStoreError(
            f"Decision 'fixture_key' is required. Allowlisted options: {sorted(FIXTURE_BUILDERS)}."
        )
    fixture_key = decisions['fixture_key']
    provenance['fixture_key'] = 'developer_approved'

    policies_to_save: dict[str, str] = {}
    if 'rollback_policy' in decisions:
        rp = decisions['rollback_policy']
        if rp not in ALLOWED_POLICIES['duplicate_record_policy']:
            raise ApprovedStoreError(f'Invalid rollback_policy: {rp!r}.')
        policies_to_save['duplicate_record_policy'] = rp
    if 'missing_field_policy' in decisions:
        mp = decisions['missing_field_policy']
        if mp not in ALLOWED_POLICIES['missing_field_policy']:
            raise ApprovedStoreError(f'Invalid missing_field_policy: {mp!r}.')
        policies_to_save['missing_field_policy'] = mp
    if 'credential_redaction_policy' in decisions:
        cp = decisions['credential_redaction_policy']
        if cp not in ALLOWED_POLICIES['credential_redaction_policy']:
            raise ApprovedStoreError(f'Invalid credential_redaction_policy: {cp!r}.')
        policies_to_save['credential_redaction_policy'] = cp
    if 'db_isolation_policy' in decisions:
        dp = decisions['db_isolation_policy']
        if dp not in ALLOWED_POLICIES['db_isolation_policy']:
            raise ApprovedStoreError(f'Invalid db_isolation_policy: {dp!r}.')
        policies_to_save['db_isolation_policy'] = dp

    # Expected status: explicit decision > applicable missing_field_policy > error.
    if 'expected_status' in decisions:
        expected_status = decisions['expected_status']
        provenance['expected_status'] = 'developer_approved'
    elif 'missing_field_policy' in decisions:
        expected_status = _POLICY_TO_STATUS[decisions['missing_field_policy']]
        provenance['expected_status'] = 'developer_approved'
    elif 'missing_field_policy' in applicable:
        expected_status = _POLICY_TO_STATUS[applicable['missing_field_policy']]
        provenance['expected_status'] = 'inferred'
    else:
        raise ApprovedStoreError("Decision 'expected_status' is required.")

    # Transaction setting.
    if 'uses_transaction' in decisions:
        uses_transaction = decisions['uses_transaction']
        provenance['uses_transaction'] = 'developer_approved'
    elif (
        applicable.get('db_isolation_policy') == 'transaction_on_atomic_db_error'
        and repro['uses_transaction']['value']
    ):
        uses_transaction = True
        provenance['uses_transaction'] = 'inferred'
    else:
        uses_transaction = bool(repro['pytest_django_db_transaction']['value'])
        provenance['uses_transaction'] = repro['pytest_django_db_transaction']['status']

    # Request body: read-only GET stays discovered None unless explicitly set.
    if 'json_body' in decisions:
        json_body = decisions['json_body']
        provenance['json_body'] = 'developer_approved'
    elif repro['request_body']['status'] == 'discovered':
        json_body = repro['request_body']['value']
        provenance['json_body'] = 'discovered'
    else:
        raise ApprovedStoreError("Decision 'json_body' is required for write endpoints.")

    query_params = decisions.get('query_params', [])
    if 'query_params' in decisions:
        provenance['query_params'] = 'developer_approved'
    else:
        provenance['query_params'] = 'discovered'

    expected_json_template = decisions.get('expected_json_template', None)
    provenance['expected_json_template'] = (
        'developer_approved' if 'expected_json_template' in decisions else 'inferred'
    )

    if response_mode == 'drf_response':
        pre_fix_import = ''
        pre_fix_name = ''
    else:
        pre_fix_import = decisions.get('pre_fix_exception_import', '')
        pre_fix_name = decisions.get('pre_fix_exception_name', inc['exception_type'])

    # Rollback assertions.
    if 'verify_no_partial_db' in decisions:
        verify_no_partial_db = decisions['verify_no_partial_db']
        provenance['verify_no_partial_db'] = 'developer_approved'
    elif (
        decisions.get('rollback_policy') == 'reject_whole_batch'
        or applicable.get('duplicate_record_policy') == 'reject_whole_batch'
    ):
        verify_no_partial_db = True
        provenance['verify_no_partial_db'] = (
            'developer_approved' if 'rollback_policy' in decisions else 'inferred'
        )
    else:
        verify_no_partial_db = bool(reg['rollback_check']['value'])
        provenance['verify_no_partial_db'] = reg['rollback_check']['status']

    absent_skus = decisions.get('absent_skus', [])
    preserved_sku = decisions.get('preserved_sku', None)
    if absent_skus or preserved_sku:
        provenance['rollback_targets'] = 'developer_approved'

    # Credential leak patterns for drf_response mode.
    if 'forbidden_response_patterns' in decisions:
        patterns = decisions['forbidden_response_patterns']
        provenance['forbidden_response_patterns'] = 'developer_approved'
    elif response_mode == 'drf_response':
        policy_choice = decisions.get('credential_redaction_policy') or applicable.get(
            'credential_redaction_policy'
        )
        if policy_choice in _STRIP_OR_REDACTED_PATTERNS:
            patterns = [_STRIP_OR_REDACTED_PATTERNS[policy_choice]]
            provenance['forbidden_response_patterns'] = (
                'developer_approved'
                if 'credential_redaction_policy' in decisions
                else 'inferred'
            )
        else:
            leak = reg.get('credential_leak_check') or {}
            candidate = (leak.get('value') or {}).get('forbidden_pattern_candidate')
            if candidate:
                patterns = [candidate]
                provenance['forbidden_response_patterns'] = 'inferred'
            else:
                raise ApprovedStoreError(
                    "Decision 'forbidden_response_patterns' or 'credential_redaction_policy' is required for drf_response recipes."
                )
    else:
        patterns = []

    raw_recipe = {
        'contract_id': contract_id,
        'match': {
            'method': inc['method'],
            'route': inc['route'],
            'exception_type': inc['exception_type'],
        },
        'url_name': url_name,
        'fixture_key': fixture_key,
        'uses_transaction': uses_transaction,
        'request_method': request_method,
        'query_params': query_params,
        'json_body': json_body,
        'pre_fix_exception_import': pre_fix_import,
        'pre_fix_exception_name': pre_fix_name,
        'expected_status': expected_status,
        'expected_json_template': expected_json_template,
        'verify_no_partial_db': verify_no_partial_db,
        'absent_skus': absent_skus,
        'preserved_sku': preserved_sku,
        'response_mode': response_mode,
        'forbidden_response_patterns': patterns,
        'provenance': provenance,
    }

    normalized = validate_approved_recipe(raw_recipe)
    contract = recipe_to_test_contract(normalized)
    match_key = (
        contract.match.method.upper(),
        contract.match.route.lstrip('/'),
        contract.match.exception_type,
    )
    single_map = {match_key: contract}
    # Dry-run both modes through existing AST + URLconf checks (writes zero files).
    generate_test_for_incident(inc, mode='reproduce', contracts=single_map)
    generate_test_for_incident(inc, mode='regression', contracts=single_map)
    return normalized, policies_to_save


def parse_json_object_input(raw_text: str, field_name: str) -> dict[str, Any] | None:
    stripped = raw_text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except ValueError as exc:
        raise ApprovedStoreError(f'Invalid JSON for {field_name}: {exc}') from exc
    if parsed is not None and not isinstance(parsed, dict):
        raise ApprovedStoreError(f'{field_name} must be a JSON object or empty.')
    return parsed
