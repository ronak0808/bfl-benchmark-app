import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from regression_contracts.analyzer import analyze_django_app, format_analysis_summary


class Command(BaseCommand):
    help = (
        'Run read-only static analysis of the Django application and testing setup. '
        'Does not modify application files, databases, or BFL.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--format',
            choices=('text', 'json'),
            default='text',
            help='Output format for stdout: text summary (default) or json.',
        )
        parser.add_argument(
            '--output',
            default=None,
            help='Optional path to write the JSON report to (never overwrites without --force).',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Allow overwriting an existing file specified with --output.',
        )

    def handle(self, *args, **options):
        output_arg = options['output']
        output_path = Path(output_arg) if output_arg is not None else None

        if output_path is not None and output_path.exists() and not options['force']:
            raise CommandError(
                f'Output file already exists: {output_path}. Use --force to overwrite.'
            )

        report = analyze_django_app()
        json_text = json.dumps(report, indent=2, sort_keys=True) + '\n'

        if output_path is not None:
            try:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json_text, encoding='utf-8')
            except OSError as exc:
                raise CommandError(
                    f'Unable to write analysis output to {output_path}.'
                ) from exc

        if options['format'] == 'json':
            self.stdout.write(json_text)
        else:
            summary = format_analysis_summary(report)
            self.stdout.write(summary)
            if output_path is not None:
                self.stdout.write(f'\nWrote JSON analysis report to: {output_path}')
