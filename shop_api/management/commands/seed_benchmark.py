from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shop_api.models import Customer, Discount, Order, OrderItem, Product

SEED_CUSTOMERS = [
    {
        'email': 'ada@example.com',
        'name': 'Ada Lovelace',
    },
    {
        'email': 'grace@example.com',
        'name': 'Grace Hopper',
    },
]

SEED_PRODUCTS = [
    {
        'sku': 'SKU-KB-100',
        'name': 'Mechanical Keyboard',
        'unit_price': Decimal('120.00'),
        'stock_quantity': 15,
    },
    {
        'sku': 'SKU-HUB-200',
        'name': 'USB-C Hub',
        'unit_price': Decimal('49.99'),
        'stock_quantity': 40,
    },
    {
        'sku': 'SKU-MSE-300',
        'name': 'Ergonomic Mouse',
        'unit_price': Decimal('79.50'),
        'stock_quantity': 0,
    },
    {
        'sku': 'SKU-MNT-400',
        'name': '27-inch Monitor',
        'unit_price': Decimal('349.00'),
        'stock_quantity': 8,
    },
]

SEED_DISCOUNTS = [
    {
        'code': 'WELCOME10',
        'percent_off': Decimal('10.00'),
        'is_active': True,
    },
    {
        'code': 'HOLIDAY15',
        'percent_off': Decimal('15.00'),
        'is_active': True,
    },
    {
        'code': 'EXPIRED20',
        'percent_off': Decimal('20.00'),
        'is_active': False,
    },
]

SEED_ORDERS = [
    {
        'seed_key': 'order-normal-discounted',
        'customer_email': 'ada@example.com',
        'discount_code': 'WELCOME10',
        'status': Order.STATUS_PAID,
        'shipping_fee': Decimal('8.50'),
        'metadata': {
            'seed_key': 'order-normal-discounted',
            'channel': 'web',
            'address': {
                'city': 'London',
                'postal_code': 'SW1A 1AA',
            },
        },
        'items': [
            {
                'product_sku': 'SKU-KB-100',
                'quantity': 2,
                'unit_price': Decimal('120.00'),
            },
            {
                'product_sku': 'SKU-HUB-200',
                'quantity': 1,
                'unit_price': Decimal('49.99'),
            },
        ],
    },
    {
        'seed_key': 'order-empty-no-discount',
        'customer_email': 'grace@example.com',
        'discount_code': None,
        'status': Order.STATUS_PENDING,
        'shipping_fee': Decimal('0.00'),
        'metadata': {
            'seed_key': 'order-empty-no-discount',
            'channel': 'api',
        },
        'items': [],
    },
    {
        'seed_key': 'order-standard-no-discount',
        'customer_email': 'grace@example.com',
        'discount_code': None,
        'status': Order.STATUS_PAID,
        'shipping_fee': Decimal('12.00'),
        'metadata': {
            'seed_key': 'order-standard-no-discount',
            'channel': 'web',
        },
        'items': [
            {
                'product_sku': 'SKU-MNT-400',
                'quantity': 1,
                'unit_price': Decimal('349.00'),
            },
        ],
    },
]


class Command(BaseCommand):
    help = 'Seed predictable, idempotent benchmark data for shop_api.'

    @transaction.atomic
    def handle(self, *args, **options):
        stats = {
            'customers': {'created': 0, 'updated': 0},
            'products': {'created': 0, 'updated': 0},
            'discounts': {'created': 0, 'updated': 0},
            'orders': {'created': 0, 'updated': 0},
            'order_items': {'created': 0, 'updated': 0, 'deleted': 0},
        }

        customers = {}
        for spec in SEED_CUSTOMERS:
            obj, created = Customer.objects.update_or_create(
                email=spec['email'],
                defaults={'name': spec['name']},
            )
            obj.full_clean()
            customers[obj.email] = obj
            stats['customers']['created' if created else 'updated'] += 1

        products = {}
        for spec in SEED_PRODUCTS:
            obj, created = Product.objects.update_or_create(
                sku=spec['sku'],
                defaults={
                    'name': spec['name'],
                    'unit_price': spec['unit_price'],
                    'stock_quantity': spec['stock_quantity'],
                },
            )
            obj.full_clean()
            products[obj.sku] = obj
            stats['products']['created' if created else 'updated'] += 1

        discounts = {}
        for spec in SEED_DISCOUNTS:
            obj, created = Discount.objects.update_or_create(
                code=spec['code'],
                defaults={
                    'percent_off': spec['percent_off'],
                    'is_active': spec['is_active'],
                },
            )
            obj.full_clean()
            discounts[obj.code] = obj
            stats['discounts']['created' if created else 'updated'] += 1

        for spec in SEED_ORDERS:
            customer = customers[spec['customer_email']]
            discount = (
                discounts[spec['discount_code']]
                if spec['discount_code'] is not None
                else None
            )
            defaults = {
                'customer': customer,
                'discount': discount,
                'status': spec['status'],
                'shipping_fee': spec['shipping_fee'],
                'metadata': spec['metadata'],
            }
            matches = list(
                Order.objects.filter(metadata__seed_key=spec['seed_key'])
            )
            if len(matches) > 1:
                raise CommandError(
                    f"Duplicate orders found for seed_key "
                    f"'{spec['seed_key']}' ({len(matches)} rows). "
                    f'Remove duplicates before re-running seed_benchmark.'
                )
            order = matches[0] if matches else None
            if order is None:
                order = Order.objects.create(**defaults)
                created = True
            else:
                for field, value in defaults.items():
                    setattr(order, field, value)
                order.save()
                created = False
            order.full_clean()
            stats['orders']['created' if created else 'updated'] += 1

            expected_product_ids = set()
            for item_spec in spec['items']:
                product = products[item_spec['product_sku']]
                expected_product_ids.add(product.id)
                item_matches = list(
                    OrderItem.objects.filter(order=order, product=product)
                )
                if len(item_matches) > 1:
                    raise CommandError(
                        f"Duplicate order items found for order "
                        f"'{spec['seed_key']}' and product '{product.sku}' "
                        f'({len(item_matches)} rows). Resolve duplicates '
                        f'before re-running seed_benchmark.'
                    )
                item = item_matches[0] if item_matches else None
                if item is None:
                    item = OrderItem.objects.create(
                        order=order,
                        product=product,
                        quantity=item_spec['quantity'],
                        unit_price=item_spec['unit_price'],
                    )
                    item_created = True
                else:
                    item.quantity = item_spec['quantity']
                    item.unit_price = item_spec['unit_price']
                    item.save()
                    item_created = False
                item.full_clean()
                stats['order_items'][
                    'created' if item_created else 'updated'
                ] += 1

            deleted_count, _ = (
                order.items.exclude(product_id__in=expected_product_ids).delete()
            )
            stats['order_items']['deleted'] += deleted_count

        summary_parts = [
            f"{name}: "
            + ', '.join(f'{count} {action}' for action, count in counts.items())
            for name, counts in stats.items()
        ]
        self.stdout.write(
            self.style.SUCCESS(
                'Benchmark seed complete (' + '; '.join(summary_parts) + ').'
            )
        )
