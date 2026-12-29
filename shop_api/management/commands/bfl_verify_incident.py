"""Benchmark management command wrapping ``bfl_local`` verification engine."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from bfl_local.approved_store import (
    ApprovedStoreError,
    DEFAULT_APPROVED_STORE_PATH,
    load_approved_contracts_by_key,
)
from bfl_local.generator import (
    ContractNotFoundError,
    GeneratedTestValidationError,
    InvalidIncidentMetadataError,
    generate_test_for_incident,
    match_contract,
    validate_incident_metadata,
)
from bfl_local.models import is_allowed_exception_mapping
from bfl_local.verifier import (
    DEFAULT_PYTEST_TIMEOUT,
    GENERATOR_VERSION,
    MAX_SUMMARY_LENGTH,
    classify_pytest_outcome,
    classify_tooling_marker as _classify_tooling_marker,
    parse_junit_result,
    run_local_pytest as _run_local_pytest,
    safe_summary as _safe_summary,
    sha256_text as _sha256_text,
)
from bfl_sdk.client import BFLClient
from bfl_sdk.config import BFLConfig
from regression_contracts.fixtures import BENCHMARK_WORKFLOW_CONFIG

__all__ = [
    'Command',
    'DEFAULT_PYTEST_TIMEOUT',
    'GENERATOR_VERSION',
    'MAX_SUMMARY_LENGTH',
    '_classify_tooling_marker',
    '_run_local_pytest',
    '_safe_summary',
    '_sha256_text',
    'classify_pytest_outcome',
    'parse_junit_result',
]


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
        if options['timeout'] <= 0:
            raise CommandError('--timeout must be a positive integer.')

        phase = options['phase']
        store_path = Path(options['store'])
        out_dir = Path(options['out_dir'])
        submit = not options['no_submit']

        client = _build_sdk_client()
        status_code, remote_incident, fetch_err = client.fetch_project_incident(incident_id)
        if fetch_err or status_code != 200 or not isinstance(remote_incident, dict):
            raise CommandError(
                f'Unable to fetch incident #{incident_id} from BFL '
                f'(status={status_code}, reason={fetch_err or "unexpected_response"}).'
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
            f"Verified incident #{incident_id} ({generated.contract_id}, phase={phase}): "
            f'result={result}, category={category}, sha256={test_sha256[:12]}'
        )
        self.stdout.write(f'Generated local test: {target_path}')
        if summary:
            self.stdout.write(f'Summary: {summary}')

        if submit:
            res = client.report_verification(incident_id, report_payload)
            if not res.sent:
                raise CommandError(
                    f'Local verification completed ({result}), but submitting to BFL failed ({res.reason}).'
                )
            self.stdout.write(
                self.style.SUCCESS(
                    f'Submitted verification report to BFL (HTTP {res.status_code}).'
                )
            )
        else:
            self.stdout.write('Submission skipped (--no-submit).')
