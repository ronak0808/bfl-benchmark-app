"""Allowlisted fixture builders reusing existing seed_benchmark data."""

from io import StringIO

from django.core.management import call_command

from shop_api.models import Order, Product


def disable_bfl_reporting(settings):
    """Disable BFL SDK reporting for generated tests even if .env is loaded."""
    current = getattr(settings, 'BFL', {})
    base = dict(current) if isinstance(current, dict) else {}
    settings.BFL = {
        **base,
        'enabled': False,
        'url': '',
        'api_key': '',
    }
    try:
        from bfl_sdk.django.middleware import reset_django_client
    except ImportError:
        return
    reset_django_client()


def _seed_empty_order():
    call_command('seed_benchmark', stdout=StringIO())
    empty_order = Order.objects.get(metadata__seed_key='order-empty-no-discount')
    if empty_order.items.exists():
        raise AssertionError('Expected order-empty-no-discount to have zero items.')
    if 'address' in empty_order.metadata:
        raise AssertionError('Expected order-empty-no-discount to lack address metadata.')
    return {
        'path_kwargs': {'pk': empty_order.id},
        'order_id': empty_order.id,
    }


def _seed_standard_order():
    call_command('seed_benchmark', stdout=StringIO())
    standard_order = Order.objects.get(metadata__seed_key='order-standard-no-discount')
    return {
        'path_kwargs': {'pk': standard_order.id},
        'order_id': standard_order.id,
    }


def _seed_products_with_existing_sku():
    call_command('seed_benchmark', stdout=StringIO())
    if Product.objects.filter(sku='SKU-NEW-900').exists():
        raise AssertionError('Expected SKU-NEW-900 to be absent before test.')
    preserved = Product.objects.values('name', 'unit_price', 'stock_quantity').get(
        sku='SKU-KB-100'
    )
    return {
        'path_kwargs': {},
        'before_count': Product.objects.count(),
        'preserved_snapshot': preserved,
    }


FIXTURE_BUILDERS = {
    'seed_empty_order': _seed_empty_order,
    'seed_standard_order': _seed_standard_order,
    'seed_products_with_existing_sku': _seed_products_with_existing_sku,
}


def run_fixture(fixture_key):
    """Execute an allowlisted local fixture builder by key."""
    if fixture_key not in FIXTURE_BUILDERS:
        raise KeyError(f'Unknown fixture key: {fixture_key!r}')
    return FIXTURE_BUILDERS[fixture_key]()
