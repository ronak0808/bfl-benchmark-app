"""Regression-test contract package.

Uses lazy attribute loading (PEP 562) so importing ``analyzer``,
``draft_builder``, ``approved_store``, ``review_workflow``, ``generator``,
``models``, or ``runtime`` never eagerly imports benchmark-specific
``registry`` or ``fixtures`` modules.
"""

_GENERATOR_EXPORTS = frozenset(
    {
        'ContractNotFoundError',
        'GeneratedTest',
        'GeneratedTestValidationError',
        'InvalidIncidentMetadataError',
        'generate_test_for_incident',
        'match_contract',
        'normalize_route',
        'validate_generated_test_code',
    }
)
_MODEL_EXPORTS = frozenset({'ContractMatch', 'TestContract', 'WorkflowConfig'})
_REGISTRY_EXPORTS = frozenset({'CONTRACT_BY_KEY', 'CONTRACTS'})

__all__ = sorted(_GENERATOR_EXPORTS | _MODEL_EXPORTS | _REGISTRY_EXPORTS)


def __getattr__(name):
    if name in _GENERATOR_EXPORTS:
        from . import generator

        return getattr(generator, name)
    if name in _MODEL_EXPORTS:
        from . import models

        return getattr(models, name)
    if name in _REGISTRY_EXPORTS:
        from . import registry

        return getattr(registry, name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
