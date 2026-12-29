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
import subprocess
import sys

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
from regression_contracts.generator import (
    ContractNotFoundError,
    GeneratedTestValidationError,
    InvalidIncidentMetadataError,
    generate_test_for_incident,
    validate_incident_metadata,
)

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


def classify_pytest_outcome(phase: str, exit_code: int, output: str) -> tuple[str, str, str]:
    """Classify local pytest execution honestly without hiding tooling failures."""
    lowered = output.lower()
    tooling_markers = (
        ('error collecting', 'import_error'),
        ('modulenotfounderror', 'dependency_error'),
        ('importerror', 'import_error'),
        ('improperlyconfigured', 'config_error'),
        ('operationalerror', 'config_error'),
        ('no such table', 'config_error'),
        ('commanderror', 'fixture_error'),
        ('fixture \'', 'fixture_error'),
        ('expected order-empty-no-discount', 'fixture_error'),
        ('expected sku-new-900', 'fixture_error'),
    )
    if exit_code in {2, 3, 4}:
        for marker, category in tooling_markers:
            if marker in lowered:
                return 'blocked', category, _safe_summary(output)
        return 'blocked', 'tooling_error', _safe_summary(output)

    if exit_code == 5:
        return 'blocked', 'tooling_error', 'No pytest test was collected.'

    if exit_code == 1:
        for marker, category in tooling_markers:
            if marker in lowered:
                return 'blocked', category, _safe_summary(output)
        if phase in {'reproduction', 'reintroduced'}:
            category = 'assertion_failure' if 'assert not <re.match' in lowered or 'assertionerror' in lowered else 'original_bug'
            return 'passed', category, _safe_summary(output)
        return 'failed', 'assertion_failure', _safe_summary(output)

    if exit_code == 0:
        if phase == 'fixed':
            return 'passed', 'none', 'Generated regression test passed against current code.'
        return (
            'failed',
            'none',
            f'Test passed instead of reproducing the failure during {phase} phase.',
        )

    return 'blocked', 'tooling_error', _safe_summary(output)


def _run_local_pytest(test_path: Path, timeout_seconds: int = DEFAULT_PYTEST_TIMEOUT) -> tuple[int | None, str]:
    env = {
        **os.environ,
        'BFL_ENABLED': 'false',
        'BFL_INGEST_URL': '',
        'BFL_API_KEY': '',
    }
    try:
        proc = subprocess.run(
            [sys.executable, '-m', 'pytest', '-v', '--tb=short', str(test_path)],
            shell=False,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        return proc.returncode, (proc.stdout + '\n' + proc.stderr).strip()
    except subprocess.TimeoutExpired:
        return None, f'Local pytest execution timed out after {timeout_seconds}s.'
    except OSError as exc:
        return None, f'Unable to invoke pytest ({type(exc).__name__}).'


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
            contracts = load_approved_contracts_by_key(store_path, include_registry=False)
        except ApprovedStoreError as exc:
            raise CommandError(f'Unable to load approved recipes store: {exc}') from exc

        try:
            generated = generate_test_for_incident(
                validated_incident,
                mode='regression',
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
        except (GeneratedTestValidationError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        out_dir.mkdir(parents=True, exist_ok=True)
        target_path = out_dir / generated.filename
        target_path.write_text(generated.code, encoding='utf-8')
        test_sha256 = _sha256_text(generated.code)

        exit_code, output = _run_local_pytest(target_path, timeout_seconds=options['timeout'])
        if exit_code is None:
            result, category, summary = 'blocked', 'timeout', _safe_summary(output)
        else:
            result, category, summary = classify_pytest_outcome(phase, exit_code, output)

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
