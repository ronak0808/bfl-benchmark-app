import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from regression_contracts.approved_store import (
    ALLOWED_POLICIES,
    ApprovedStoreError,
    DEFAULT_APPROVED_STORE_PATH,
    load_approved_store,
    save_approved_contract,
)
from regression_contracts.draft_builder import (
    InvalidDraftIncidentError,
    build_draft_contract,
    format_draft_summary,
)
from regression_contracts.fixtures import BENCHMARK_WORKFLOW_CONFIG, FIXTURE_BUILDERS
from regression_contracts.generator import GeneratedTestValidationError
from regression_contracts.review_workflow import (
    assemble_approved_recipe,
    get_applicable_policies,
    parse_json_object_input,
    suggest_contract_id,
)


class Command(BaseCommand):
    help = (
        'Review a Stage 3 draft contract and, with explicit approval, save it '
        'to .bfl/approved_contracts.json without manually writing Python.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--incident-json',
            required=True,
            help='Path to a JSON file containing minimal incident metadata.',
        )
        parser.add_argument(
            '--decisions-json',
            default=None,
            help='Optional path to a reviewed decisions JSON file for non-interactive approval.',
        )
        parser.add_argument(
            '--store',
            default=str(DEFAULT_APPROVED_STORE_PATH),
            help='Path to approved recipes JSON store (default: .bfl/approved_contracts.json).',
        )
        parser.add_argument(
            '--approve',
            action='store_true',
            help='Explicitly approve and save in non-interactive mode (requires --decisions-json).',
        )
        parser.add_argument(
            '--use-policies',
            action='store_true',
            help='Reuse applicable project-level policies already saved in the store.',
        )
        parser.add_argument(
            '--save-policies',
            action='store_true',
            help='Persist any policy decisions provided during this review into the store.',
        )
        parser.add_argument(
            '--replace',
            action='store_true',
            help='Explicitly replace an existing approved recipe matching the same ID or key.',
        )

    def _prompt(self, label: str, default: str = '') -> str:
        suffix = f' [{default}]' if default else ''
        raw = input(f'{label}{suffix}: ')
        return raw.strip() if raw.strip() else default

    def _collect_interactive_decisions(
        self,
        draft: dict,
        applicable_policies: dict[str, str],
    ) -> tuple[dict, bool]:
        self.stdout.write('\n--- Enter only unresolved decisions (blank accepts default) ---')
        decisions: dict = {}
        decisions['contract_id'] = self._prompt('Contract ID', suggest_contract_id(draft))

        fixture_opts = sorted(FIXTURE_BUILDERS)
        self.stdout.write(f"Allowlisted fixture_key options: {', '.join(fixture_opts)}")
        decisions['fixture_key'] = self._prompt('Fixture key')

        repro = draft['reproduction_proposal']
        decision_fields = {item['field'] for item in draft.get('needs_decision', ())}

        default_status = (
            str(repro['pre_fix_status_code']['value'])
            if repro['pre_fix_status_code']['value'] is not None
            else ''
        )
        if 'expected_status' in decision_fields:
            raw_status = self._prompt('Expected post-fix HTTP status', default_status)
            try:
                decisions['expected_status'] = int(raw_status)
            except ValueError as exc:
                raise CommandError('expected_status must be an integer.') from exc

        if repro['request_body']['status'] != 'discovered':
            raw_body = self._prompt('Request JSON body (e.g., {} or null)')
            decisions['json_body'] = parse_json_object_input(raw_body, 'json_body')

        raw_expected_json = self._prompt('Expected response JSON template (blank for none)')
        decisions['expected_json_template'] = parse_json_object_input(
            raw_expected_json, 'expected_json_template'
        )

        if 'rollback_policy' in decision_fields:
            default_rp = applicable_policies.get('duplicate_record_policy', '')
            opts = ', '.join(sorted(ALLOWED_POLICIES['duplicate_record_policy']))
            decisions['rollback_policy'] = self._prompt(
                f'Rollback policy ({opts})', default_rp
            )

        if 'credential_redaction_policy' in decision_fields:
            default_cp = applicable_policies.get('credential_redaction_policy', '')
            opts = ', '.join(sorted(ALLOWED_POLICIES['credential_redaction_policy']))
            decisions['credential_redaction_policy'] = self._prompt(
                f'Credential redaction policy ({opts})', default_cp
            )

        save_policies = False
        if any(k in decisions for k in ('rollback_policy', 'credential_redaction_policy')):
            ans = self._prompt('Save policy choices for future applicable endpoints? [y/N]', 'N')
            save_policies = ans.lower() in {'y', 'yes'}

        return decisions, save_policies

    def handle(self, *args, **options):
        inc_path = Path(options['incident_json'])
        if not inc_path.is_file():
            raise CommandError(f'Incident JSON file not found: {inc_path}')
        try:
            incident = json.loads(inc_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise CommandError(f'Unable to read valid JSON from {inc_path}.') from exc

        store_path = Path(options['store'])
        try:
            store = load_approved_store(
                store_path,
                workflow_config=BENCHMARK_WORKFLOW_CONFIG,
            )
            draft = build_draft_contract(incident)
        except (ApprovedStoreError, InvalidDraftIncidentError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(format_draft_summary(draft))
        if not draft['match']['matched']:
            raise CommandError('Draft did not uniquely match an endpoint; review aborted.')

        applicable_policies = get_applicable_policies(draft, store['policies'])
        if applicable_policies:
            self.stdout.write('\nApplicable saved project policies:')
            for pk, pv in applicable_policies.items():
                self.stdout.write(f'  - {pk}: {pv}')

        save_policies = options['save_policies']
        if options['decisions_json']:
            dec_path = Path(options['decisions_json'])
            if not dec_path.is_file():
                raise CommandError(f'Decisions JSON file not found: {dec_path}')
            try:
                decisions = json.loads(dec_path.read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                raise CommandError(f'Unable to read valid JSON from {dec_path}.') from exc
            approved = bool(options['approve'])
        else:
            if options['approve']:
                raise CommandError('--approve requires --decisions-json in non-interactive mode.')
            try:
                decisions, save_policies = self._collect_interactive_decisions(
                    draft, applicable_policies
                )
            except (ApprovedStoreError, EOFError) as exc:
                self.stdout.write('Review cancelled; approved store unchanged.')
                return
            confirm = input('Approve and save this recipe? [y/N]: ').strip().lower()
            approved = confirm in {'y', 'yes'}

        try:
            recipe, policies_to_save = assemble_approved_recipe(
                draft,
                decisions,
                existing_policies=store['policies'],
                use_policies=options['use_policies'],
                workflow_config=BENCHMARK_WORKFLOW_CONFIG,
            )
        except (ApprovedStoreError, GeneratedTestValidationError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write('\nPreview approved recipe:')
        self.stdout.write(json.dumps(recipe, indent=2, sort_keys=True))

        if not approved:
            self.stdout.write('\nCancelled / preview only — approved store was not modified.')
            return

        try:
            save_approved_contract(
                recipe,
                path=store_path,
                policies=policies_to_save if save_policies else None,
                allow_replace=options['replace'],
                workflow_config=BENCHMARK_WORKFLOW_CONFIG,
            )
        except ApprovedStoreError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            self.style.SUCCESS(
                f"\nSaved approved recipe '{recipe['contract_id']}' to {store_path}"
            )
        )
