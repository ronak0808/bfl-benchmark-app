import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from bfl_local.draft_builder import (
    InvalidDraftIncidentError,
    build_draft_contract,
    compare_draft_with_existing_contracts,
    format_draft_summary,
)
from regression_contracts.registry import CONTRACT_BY_KEY


class Command(BaseCommand):
    help = (
        'Build a deterministic draft testing recipe from incident metadata and '
        'Stage 2 static analysis. Never modifies contracts or generates executable tests.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--incident-json',
            required=True,
            help='Path to a JSON file containing minimal incident metadata.',
        )
        parser.add_argument(
            '--format',
            choices=('text', 'json'),
            default='text',
            help='Output format: text summary (default) or json.',
        )
        parser.add_argument(
            '--compare-existing',
            action='store_true',
            help='For evaluation only: compare the already-built draft to existing contracts.',
        )

    def handle(self, *args, **options):
        json_path = Path(options['incident_json'])
        if not json_path.is_file():
            raise CommandError(f'Incident JSON file not found: {json_path}')

        try:
            incident = json.loads(json_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise CommandError(f'Unable to read valid JSON from {json_path}.') from exc

        try:
            draft = build_draft_contract(incident)
        except InvalidDraftIncidentError as exc:
            raise CommandError(str(exc)) from exc

        if options['compare_existing']:
            draft['evaluation'] = compare_draft_with_existing_contracts(
                draft, contracts=CONTRACT_BY_KEY
            )

        if options['format'] == 'json':
            self.stdout.write(json.dumps(draft, indent=2, sort_keys=True) + '\n')
        else:
            self.stdout.write(format_draft_summary(draft))
