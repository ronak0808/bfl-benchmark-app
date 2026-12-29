"""Application-owned deterministic regression-test contracts for bfl-benchmark-app.

Test-only package: must never be imported by production views or sent to BFL/Gemini.
"""

from .generator import (
    ContractNotFoundError,
    GeneratedTest,
    InvalidIncidentMetadataError,
    GeneratedTestValidationError,
    generate_test_for_incident,
    match_contract,
    normalize_route,
    validate_generated_test_code,
)
from .registry import CONTRACT_BY_KEY, CONTRACTS, ContractMatch, TestContract

__all__ = [
    'CONTRACT_BY_KEY',
    'CONTRACTS',
    'ContractMatch',
    'ContractNotFoundError',
    'GeneratedTest',
    'GeneratedTestValidationError',
    'InvalidIncidentMetadataError',
    'TestContract',
    'generate_test_for_incident',
    'match_contract',
    'normalize_route',
    'validate_generated_test_code',
]
