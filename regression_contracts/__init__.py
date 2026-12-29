"""Benchmark-specific regression contracts and fixtures consuming ``bfl_local``."""

from bfl_local import (
    ContractMatch,
    ContractNotFoundError,
    GeneratedTest,
    GeneratedTestValidationError,
    InvalidIncidentMetadataError,
    TestContract,
    WorkflowConfig,
    generate_test_for_incident,
    match_contract,
    normalize_route,
    validate_generated_test_code,
)

__all__ = [
    'CONTRACT_BY_KEY',
    'CONTRACTS',
    'ContractMatch',
    'ContractNotFoundError',
    'GeneratedTest',
    'GeneratedTestValidationError',
    'InvalidIncidentMetadataError',
    'TestContract',
    'WorkflowConfig',
    'generate_test_for_incident',
    'match_contract',
    'normalize_route',
    'validate_generated_test_code',
]


def __getattr__(name):
    if name in {'CONTRACT_BY_KEY', 'CONTRACTS'}:
        from . import registry

        return getattr(registry, name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
