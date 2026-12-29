import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from regression_contracts import (
    ContractNotFoundError,
    GeneratedTestValidationError,
    InvalidIncidentMetadataError,
    generate_test_for_incident,
)
from regression_contracts.approved_store import (
    ApprovedStoreError,
    load_approved_contracts_by_key,
)


class Command(BaseCommand):
    help = 'Generate a concrete pytest test from BFL incident metadata and local contracts.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--incident-json',
            required=True,
            help='Path to a JSON file containing minimal BFL incident metadata.',
        )
        parser.add_argument(
            '--mode',
            choices=('reproduce', 'regression'),
            default='regression',
            help='Test mode to generate: reproduce (pre-fix) or regression (post-fix).',
        )
        parser.add_argument(
            '--out-dir',
            default='generated_tests',
            help='Output directory for the generated pytest file.',
        )
        parser.add_argument(
            '--approved-store',
            default=None,
            help='Optional path to .bfl/approved_contracts.json to load approved JSON recipes.',
        )

    def handle(self, *args, **options):
        json_path = Path(options['incident_json'])
        if not json_path.is_file():
            raise CommandError(f'Incident JSON file not found: {json_path}')

        try:
            incident = json.loads(json_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise CommandError(f'Unable to read valid JSON from {json_path}.') from exc

        contracts = None
        if options['approved_store']:
            try:
                contracts = load_approved_contracts_by_key(options['approved_store'])
            except ApprovedStoreError as exc:
                raise CommandError(str(exc)) from exc

        try:
            generated = generate_test_for_incident(
                incident,
                mode=options['mode'],
                contracts=contracts,
            )
        except (
            InvalidIncidentMetadataError,
            ContractNotFoundError,
            GeneratedTestValidationError,
            ValueError,
        ) as exc:
            raise CommandError(str(exc)) from exc

        out_dir = Path(options['out_dir'])
        out_dir.mkdir(parents=True, exist_ok=True)
        target_path = out_dir / generated.filename
        target_path.write_text(generated.code, encoding='utf-8')
        self.stdout.write(
            self.style.SUCCESS(
                f"Generated {generated.mode} test for contract '{generated.contract_id}': {target_path}"
            )
        )
