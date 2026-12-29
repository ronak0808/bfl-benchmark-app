"""Local incident-to-verification workflow command.

Fetches minimal incident metadata from BFL using project-key auth, matches it
against local approved JSON recipes, generates and runs pytest strictly inside
the local environment, and submits only a small structured verification report
back to BFL (never application source code, fixtures, or generated test code).
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any
import xml.etree.ElementTree as ET

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from bfl_sdk.client import BFLClient
from bfl_sdk.config import BFLConfig
from regression_contracts.analyzer import redact_secret_text
from regression_contracts.approved_store import (
    ApprovedStoreError,
    DEFAULT_APPROVED_STORE_PATH,
    load_approved_contracts_by_key,
)
from regression_contracts.fixtures import BENCHMARK_WORKFLOW_CONFIG
from regression_contracts.generator import (
    ContractNotFoundError,
    GeneratedTestValidationError,
    InvalidIncidentMetadataError,
    generate_test_for_incident,
    match_contract,
    validate_incident_metadata,
)
from regression_contracts.models import is_allowed_exception_mapping

GENERATOR_VERSION = '1.0'
MAX_SUMMARY_LENGTH = 500
DEFAULT_PYTEST_TIMEOUT = 60


def _build_sdk_client() -> BFLClient:
    raw_cfg = getattr(settings, 'BFL', {})
    if not isinstance(raw_cfg, dict):
        raise CommandError('settings.BFL must be a dictionary.')
    try:
        config = BFLConfig.from_env(
            url=raw_cfg.get('url') or None,
            api_key=raw_cfg.get('api_key') or None,
            enabled=True,
            timeout=raw_cfg.get('timeout', 5.0),
            delivery_mode='sync',
        )
    except ValueError as exc:
        raise CommandError(f'Invalid BFL configuration: {exc}') from exc
    if not config.url or not config.api_key:
        raise CommandError(
            'BFL_INGEST_URL and BFL_API_KEY must be configured to fetch incidents and submit reports.'
        )
    return BFLClient(config)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _safe_summary(text: str, max_length: int = MAX_SUMMARY_LENGTH) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    snippet = ' | '.join(lines[-4:]) if lines else ''
    redacted, _ = redact_secret_text(snippet, max_length=max_length)
    return redacted[:max_length]


_EXC_PREFIX_RE = re.compile(
    r'^([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*(?::|$)'
)
_DRF_MATCH_ASSERT_RE = re.compile(
    r'^(?:AssertionError:\s*)?assert not <re\.Match object\b',
    re.IGNORECASE,
)


def parse_junit_result(junit_xml: str | None) -> dict[str, Any]:
    """Parse pytest's built-in JUnit XML into structured test failure metadata.

    Strictly inspects <testcase>, <error>, <failure>, and <skipped> elements.
    Never scans <system-out>, <system-err>, or traceback body text for
    exception names.
    """
    empty = {
        'valid': False,
        'error_reason': 'missing_junit_xml',
        'testcase_count': 0,
        'has_error': False,
        'has_skipped': False,
        'failure_count': 0,
        'error_message': '',
        'failure_message': '',
        'failure_body': '',
        'exception_class': None,
        'qualified_exception': None,
    }
    if not junit_xml or not isinstance(junit_xml, str):
        return empty
    try:
        root = ET.fromstring(junit_xml)
    except ET.ParseError:
        return {**empty, 'error_reason': 'malformed_junit_xml'}

    if root.tag not in {'testsuites', 'testsuite'}:
        return {**empty, 'error_reason': 'unexpected_junit_root'}

    testcases = list(root.iter('testcase'))
    if len(testcases) != 1:
        return {
            **empty,
            'error_reason': f'expected_single_testcase_got_{len(testcases)}',
            'testcase_count': len(testcases),
        }

    tc = testcases[0]
    errors = tc.findall('error')
    failures = tc.findall('failure')
    skipped = tc.findall('skipped')

    error_message = (errors[0].attrib.get('message') or '').strip() if errors else ''
    failure_message = (failures[0].attrib.get('message') or '').strip() if failures else ''
    failure_body = (failures[0].text or '') if failures else ''

    exception_class = None
    qualified_exception = None
    if failure_message:
        first_line = failure_message.splitlines()[0].strip()
        match = _EXC_PREFIX_RE.match(first_line)
        if match:
            qualified_exception = match.group(1)
            exception_class = qualified_exception.rsplit('.', 1)[-1]

    return {
        'valid': True,
        'error_reason': '',
        'testcase_count': 1,
        'has_error': bool(errors),
        'has_skipped': bool(skipped),
        'failure_count': len(failures),
        'error_message': error_message,
        'failure_message': failure_message,
        'failure_body': failure_body,
        'exception_class': exception_class,
        'qualified_exception': qualified_exception,
    }


def _is_expected_drf_pattern_failure(
    parsed: dict[str, Any],
    forbidden_patterns: tuple[str, ...] = (),
) -> bool:
    """Confirm the failure is specifically the expected DRF forbidden-pattern assert."""
    if not parsed.get('valid') or parsed.get('failure_count') != 1:
        return False
    exc_cls = parsed.get('exception_class')
    if exc_cls not in (None, 'AssertionError'):
        return False
    msg = (parsed.get('failure_message') or '').strip()
    if not _DRF_MATCH_ASSERT_RE.match(msg):
        return False
    if not forbidden_patterns:
        return True
    # Verify the failing assertion line in <failure> actually invoked re.search
    # with one of the contract's configured forbidden patterns.
    body_lines = [line.strip() for line in (parsed.get('failure_body') or '').splitlines()]
    assert_lines = [
        line for line in body_lines if line.startswith('assert not re.search(')
    ]
    if not assert_lines:
        return False
    return any(
        repr(pattern) in line for line in assert_lines for pattern in forbidden_patterns
    )


def _classify_tooling_marker(
    text: str,
    *,
    extra_fixture_markers: tuple[str, ...] = (),
) -> str | None:
    lowered = text.lower()
    tooling_markers: tuple[tuple[str, str], ...] = (
        ('error collecting', 'import_error'),
        ('modulenotfounderror', 'dependency_error'),
        ('importerror', 'import_error'),
        ('improperlyconfigured', 'config_error'),
        ('operationalerror', 'config_error'),
        ('no such table', 'config_error'),
        ('commanderror', 'fixture_error'),
        ("fixture '", 'fixture_error'),
        ('fixture "', 'fixture_error'),
        *((marker.lower(), 'fixture_error') for marker in extra_fixture_markers),
    )
    for marker, category in tooling_markers:
        if marker in lowered:
            return category
    return None


def classify_pytest_outcome(
    phase: str,
    exit_code: int,
    output: str,
    *,
    generator_mode: str | None = None,
    response_mode: str = 'exception',
    expected_exception: str | None = None,
    junit_xml: str | None = None,
    forbidden_patterns: tuple[str, ...] = (),
    extra_fixture_markers: tuple[str, ...] = (),
) -> tuple[str, str, str]:
    """Classify local pytest execution using structured JUnit XML when available.

    - In ``reproduction`` phase (``generator_mode='reproduce'``), only
      ``exit_code == 0`` with a single non-skipped passing testcase proves the
      original failure reproduced.
    - In ``fixed`` phase (``generator_mode='regression'``), only
      ``exit_code == 0`` with a single non-skipped passing testcase passes.
    - In ``reintroduced`` phase (``generator_mode='regression'``), structured
      JUnit XML is REQUIRED. Only an exact exception-class match (for
      ``exception`` mode) or the exact ``assert not re.search(<pattern>, ...)``
      assertion failure (for ``drf_response`` mode) counts as ``passed``.
      Missing, malformed, or ambiguous results never count as ``passed``.
    """
    effective_mode = generator_mode or ('reproduce' if phase == 'reproduction' else 'regression')
    parsed = parse_junit_result(junit_xml) if junit_xml is not None else None

    if exit_code in {2, 3, 4}:
        category = _classify_tooling_marker(
            output, extra_fixture_markers=extra_fixture_markers
        ) or 'tooling_error'
        return 'blocked', category, _safe_summary(output)

    if exit_code == 5:
        return 'blocked', 'tooling_error', 'No pytest test was collected.'

    if exit_code not in {0, 1}:
        return 'blocked', 'tooling_error', _safe_summary(output)

    if parsed is not None and not parsed['valid']:
        return 'blocked', 'tooling_error', f"Invalid structured pytest result ({parsed['error_reason']})."

    if parsed is not None and parsed['has_error']:
        category = _classify_tooling_marker(
            parsed['error_message'] + '\n' + output,
            extra_fixture_markers=extra_fixture_markers,
        ) or 'tooling_error'
        return 'blocked', category, _safe_summary(parsed['error_message'] or output)

    if parsed is not None and parsed['has_skipped']:
        return 'blocked', 'tooling_error', 'Generated test was unexpectedly skipped.'

    if exit_code == 1:
        # Check tooling markers only in the structured failure message (or output
        # if JUnit XML wasn't provided), avoiding false triggers on unrelated text.
        tooling_source = parsed['failure_message'] if parsed is not None else output
        tooling_cat = _classify_tooling_marker(
            tooling_source, extra_fixture_markers=extra_fixture_markers
        )
        if tooling_cat is not None:
            return 'blocked', tooling_cat, _safe_summary(tooling_source)

        if phase == 'reproduction' and effective_mode == 'reproduce':
            msg = (parsed['failure_message'] if parsed is not None else output).lower()
            if 'did not raise' in msg:
                return 'failed', 'none', _safe_summary(parsed['failure_message'] if parsed else output)
            if 'assertionerror' in msg or re.search(r'(?:^|\n)\s*(?:e\s+)?assert\s+', msg):
                return 'failed', 'assertion_failure', _safe_summary(parsed['failure_message'] if parsed else output)
            return 'failed', 'unexpected_exception', _safe_summary(parsed['failure_message'] if parsed else output)

        if phase == 'reintroduced':
            if parsed is None or not parsed['valid'] or parsed['failure_count'] != 1:
                return (
                    'blocked',
                    'tooling_error',
                    'Missing structured JUnit XML result for reintroduced verification.',
                )
            if response_mode == 'drf_response':
                if _is_expected_drf_pattern_failure(parsed, forbidden_patterns):
                    return 'passed', 'original_bug', _safe_summary(parsed['failure_message'])
                msg_lower = parsed['failure_message'].lower()
                if msg_lower.startswith('assert ') or parsed['exception_class'] == 'AssertionError':
                    return 'failed', 'assertion_failure', _safe_summary(parsed['failure_message'])
                return 'failed', 'unexpected_exception', _safe_summary(parsed['failure_message'])

            if expected_exception:
                if '.' in expected_exception:
                    actual_qual = parsed.get('qualified_exception') or ''
                    if actual_qual == expected_exception or actual_qual.endswith(
                        f'.{expected_exception}'
                    ):
                        return 'passed', 'original_bug', _safe_summary(parsed['failure_message'])
                elif parsed['exception_class'] == expected_exception:
                    return 'passed', 'original_bug', _safe_summary(parsed['failure_message'])
            msg_lower = parsed['failure_message'].lower()
            if msg_lower.startswith('assert ') or parsed['exception_class'] == 'AssertionError':
                return 'failed', 'assertion_failure', _safe_summary(parsed['failure_message'])
            return 'failed', 'unexpected_exception', _safe_summary(parsed['failure_message'])

        summary_src = parsed['failure_message'] if parsed is not None else output
        return 'failed', 'assertion_failure', _safe_summary(summary_src)

    # exit_code == 0
    if phase == 'reproduction' and effective_mode == 'reproduce':
        return (
            'passed',
            'original_bug',
            (
                f'Confirmed exact original exception ({expected_exception}).'
                if response_mode == 'exception' and expected_exception
                else 'Confirmed original DRF failure response.'
            ),
        )
    if phase == 'fixed':
        return 'passed', 'none', 'Generated regression test passed against current code.'
    return (
        'failed',
        'none',
        f'Test passed instead of reproducing the failure during {phase} phase.',
    )


def _run_local_pytest(
    test_path: Path,
    timeout_seconds: int = DEFAULT_PYTEST_TIMEOUT,
) -> tuple[int | None, str, str | None]:
    env = {
        **os.environ,
        'BFL_ENABLED': 'false',
        'BFL_INGEST_URL': '',
        'BFL_API_KEY': '',
    }
    with tempfile.TemporaryDirectory(prefix='bfl_pytest_') as tmp_dir:
        junit_path = Path(tmp_dir) / 'junit.xml'
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    '-m',
                    'pytest',
                    '-v',
                    '--tb=short',
                    f'--junitxml={junit_path}',
                    str(test_path),
                ],
                shell=False,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            junit_xml = (
                junit_path.read_text(encoding='utf-8') if junit_path.is_file() else None
            )
            return proc.returncode, (proc.stdout + '\n' + proc.stderr).strip(), junit_xml
        except subprocess.TimeoutExpired:
            return None, f'Local pytest execution timed out after {timeout_seconds}s.', None
        except OSError as exc:
            return None, f'Unable to invoke pytest ({type(exc).__name__}).', None


class Command(BaseCommand):
    help = (
        'Fetch an incident from BFL using project-key auth, match it to local '
        'approved JSON recipes, run the generated pytest test locally, and '
        'submit a small structured verification report back to BFL.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--incident-id',
            type=int,
            required=True,
            help='ID of the incident in BFL belonging to this project.',
        )
        parser.add_argument(
            '--phase',
            choices=('reproduction', 'fixed', 'reintroduced'),
            default='reproduction',
            help='Verification phase matching the code version currently checked out locally.',
        )
        parser.add_argument(
            '--store',
            default=str(DEFAULT_APPROVED_STORE_PATH),
            help='Path to approved JSON recipes store (default: .bfl/approved_contracts.json).',
        )
        parser.add_argument(
            '--out-dir',
            default='generated_tests',
            help='Local output directory for the generated pytest file.',
        )
        parser.add_argument(
            '--timeout',
            type=int,
            default=DEFAULT_PYTEST_TIMEOUT,
            help='Timeout in seconds for local pytest execution.',
        )
        parser.add_argument(
            '--no-submit',
            action='store_true',
            help='Run locally without submitting the verification report to BFL.',
        )

    def handle(self, *args, **options):
        incident_id = options['incident_id']
        if incident_id <= 0:
            raise CommandError('--incident-id must be a positive integer.')
        phase = options['phase']
        store_path = Path(options['store'])
        out_dir = Path(options['out_dir'])
        submit = not options['no_submit']

        client = _build_sdk_client()

        status_code, remote_incident, fetch_err = client.fetch_project_incident(incident_id)
        if fetch_err or remote_incident is None:
            if status_code == 404:
                raise CommandError(
                    f'Incident #{incident_id} was not found for this project.'
                )
            if status_code in {401, 403}:
                raise CommandError(
                    'BFL rejected project API key credentials when fetching the incident.'
                )
            raise CommandError(
                f'Failed to fetch incident #{incident_id} from BFL ({fetch_err or f"HTTP {status_code}"}).'
            )

        if remote_incident.get('id') != incident_id:
            raise CommandError('BFL returned an unexpected incident ID; aborting.')

        try:
            validated_incident = validate_incident_metadata(remote_incident)
        except InvalidIncidentMetadataError as exc:
            raise CommandError(f'Invalid incident metadata returned by BFL: {exc}') from exc

        try:
            contracts = load_approved_contracts_by_key(
                store_path,
                include_registry=False,
                workflow_config=BENCHMARK_WORKFLOW_CONFIG,
            )
        except ApprovedStoreError as exc:
            raise CommandError(f'Unable to load approved recipes store: {exc}') from exc

        try:
            contract, _normalized = match_contract(
                validated_incident,
                contracts=contracts,
            )
        except ContractNotFoundError as exc:
            report = {
                'contract_id': 'unmatched',
                'test_sha256': '0' * 64,
                'generator_version': GENERATOR_VERSION,
                'phase': phase,
                'result': 'blocked',
                'failure_category': 'missing_recipe',
                'failure_summary': 'No approved JSON recipe matches this incident.',
            }
            if submit:
                client.report_verification(incident_id, report)
            raise CommandError(
                f'{exc} Run review_bfl_test to review and approve a recipe first.'
            ) from exc

        generator_mode = 'reproduce' if phase == 'reproduction' else 'regression'
        expected_exception = contract.pre_fix_exception_name or ''
        if contract.response_mode == 'exception':
            exact_exc = expected_exception == validated_incident['exception_type']
            model_exc = is_allowed_exception_mapping(
                contract.pre_fix_exception_import,
                expected_exception,
                validated_incident['exception_type'],
                allowlist=BENCHMARK_WORKFLOW_CONFIG.model_exception_allowlist,
            )
            if not expected_exception or (not exact_exc and not model_exc):
                report = {
                    'contract_id': contract.contract_id,
                    'test_sha256': '0' * 64,
                    'generator_version': GENERATOR_VERSION,
                    'phase': phase,
                    'result': 'blocked',
                    'failure_category': 'config_error',
                    'failure_summary': (
                        'Approved recipe expected exception is missing or does not match '
                        'the incident exception type.'
                    ),
                }
                if submit:
                    client.report_verification(incident_id, report)
                raise CommandError(report['failure_summary'])

        try:
            generated = generate_test_for_incident(
                validated_incident,
                mode=generator_mode,
                contracts=contracts,
                workflow_config=BENCHMARK_WORKFLOW_CONFIG,
            )
        except (GeneratedTestValidationError, ValueError) as exc:
            report = {
                'contract_id': contract.contract_id,
                'test_sha256': '0' * 64,
                'generator_version': GENERATOR_VERSION,
                'phase': phase,
                'result': 'blocked',
                'failure_category': 'config_error',
                'failure_summary': _safe_summary(str(exc)),
            }
            if submit:
                client.report_verification(incident_id, report)
            raise CommandError(str(exc)) from exc

        out_dir.mkdir(parents=True, exist_ok=True)
        target_path = out_dir / generated.filename
        target_path.write_text(generated.code, encoding='utf-8')
        test_sha256 = _sha256_text(generated.code)

        exit_code, output, junit_xml = _run_local_pytest(
            target_path,
            timeout_seconds=options['timeout'],
        )
        if exit_code is None:
            result, category, summary = 'blocked', 'timeout', _safe_summary(output)
        else:
            result, category, summary = classify_pytest_outcome(
                phase,
                exit_code,
                output,
                generator_mode=generator_mode,
                response_mode=contract.response_mode,
                expected_exception=expected_exception or validated_incident['exception_type'],
                junit_xml=junit_xml,
                forbidden_patterns=contract.forbidden_response_patterns,
                extra_fixture_markers=BENCHMARK_WORKFLOW_CONFIG.fixture_error_markers,
            )

        report_payload = {
            'contract_id': generated.contract_id,
            'test_sha256': test_sha256,
            'generator_version': GENERATOR_VERSION,
            'phase': phase,
            'result': result,
            'failure_category': category,
            'failure_summary': summary,
        }

        self.stdout.write(
            f"Incident #{incident_id} | contract={generated.contract_id} | "
            f"phase={phase} | result={result} | category={category}"
        )
        self.stdout.write(f'Local test: {target_path} (sha256={test_sha256[:12]})')

        if submit:
            res = client.report_verification(incident_id, report_payload)
            if not res.sent:
                raise CommandError(
                    f'Local verification finished ({result}), but failed to submit report to BFL '
                    f'({res.reason or f"HTTP {res.status_code}"}).'
                )
            self.stdout.write(
                self.style.SUCCESS(
                    f'Submitted {phase} verification report ({result}) to BFL (HTTP {res.status_code}).'
                )
            )
