import json
from decimal import Decimal
from io import StringIO
from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.urls import reverse
from rest_framework.test import APIClient

from .models import Customer, Discount, Order, OrderItem, Product
from .serializers import (
    CustomerSerializer,
    DiscountSerializer,
    OrderDetailSerializer,
    ProductSerializer,
)


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def sample_customer(db):
    return Customer.objects.create(name='Ada Lovelace', email='ada@example.com')


@pytest.fixture
def sample_product(db):
    return Product.objects.create(
        sku='SKU-100',
        name='Mechanical Keyboard',
        unit_price=Decimal('120.00'),
        stock_quantity=15,
    )


@pytest.fixture
def sample_discount(db):
    return Discount.objects.create(
        code='WELCOME10',
        percent_off=Decimal('10.00'),
        is_active=True,
    )


@pytest.fixture
def sample_order(sample_customer, sample_product, sample_discount):
    order = Order.objects.create(
        customer=sample_customer,
        discount=sample_discount,
        status=Order.STATUS_PAID,
        shipping_fee=Decimal('8.50'),
        metadata={'channel': 'web'},
    )
    OrderItem.objects.create(
        order=order,
        product=sample_product,
        quantity=2,
        unit_price=Decimal('120.00'),
    )
    return order


@pytest.mark.django_db
def test_model_relationships_and_strings(sample_order, sample_customer, sample_discount, sample_product):
    assert list(sample_customer.orders.all()) == [sample_order]
    assert list(sample_discount.orders.all()) == [sample_order]
    assert sample_order.items.count() == 1
    item = sample_order.items.first()
    assert item.product == sample_product
    assert str(sample_customer) == 'Ada Lovelace (ada@example.com)'
    assert str(sample_product) == 'SKU-100 - Mechanical Keyboard'
    assert str(sample_discount) == 'WELCOME10 (10.00%)'
    assert str(sample_order) == f'Order #{sample_order.id} (paid)'
    assert str(item) == f'2 x SKU-100 (Order #{sample_order.id})'


@pytest.mark.django_db
def test_deleting_discount_sets_order_discount_to_null(sample_order, sample_discount):
    sample_discount.delete()
    sample_order.refresh_from_db()
    assert sample_order.discount is None


@pytest.mark.django_db
def test_model_validators_reject_invalid_values(sample_customer, sample_product, sample_order):
    bad_product = Product(sku='BAD-1', name='Bad', unit_price=Decimal('-1.00'), stock_quantity=1)
    with pytest.raises(ValidationError):
        bad_product.full_clean()

    bad_discount = Discount(code='TOOMUCH', percent_off=Decimal('150.00'))
    with pytest.raises(ValidationError):
        bad_discount.full_clean()

    bad_item = OrderItem(
        order=sample_order,
        product=sample_product,
        quantity=0,
        unit_price=Decimal('10.00'),
    )
    with pytest.raises(ValidationError):
        bad_item.full_clean()


@pytest.mark.django_db
def test_customer_and_discount_serializers_validate_input():
    customer_ser = CustomerSerializer(data={'name': 'Grace', 'email': 'not-an-email'})
    assert not customer_ser.is_valid()
    assert 'email' in customer_ser.errors

    discount_ser = DiscountSerializer(data={'code': 'OVER', 'percent_off': '101.00'})
    assert not discount_ser.is_valid()
    assert 'percent_off' in discount_ser.errors


@pytest.mark.django_db
def test_product_serializer_rejects_duplicate_sku_and_negative_price(sample_product):
    dup = ProductSerializer(
        data={'sku': sample_product.sku, 'name': 'Other', 'unit_price': '10.00', 'stock_quantity': 1}
    )
    assert not dup.is_valid()
    assert 'sku' in dup.errors

    neg = ProductSerializer(
        data={'sku': 'SKU-NEG', 'name': 'Neg', 'unit_price': '-5.00', 'stock_quantity': 1}
    )
    assert not neg.is_valid()
    assert 'unit_price' in neg.errors


@pytest.mark.django_db
def test_order_detail_serializer_calculates_totals_with_active_discount(sample_order):
    data = OrderDetailSerializer(sample_order).data
    assert data['subtotal'] == '240.00'
    assert data['discount_amount'] == '24.00'
    assert data['total'] == '224.50'
    assert data['items'][0]['line_total'] == '240.00'


@pytest.mark.django_db
def test_order_detail_serializer_ignores_inactive_discount(sample_order, sample_discount):
    sample_discount.is_active = False
    sample_discount.save()
    sample_order.refresh_from_db()

    data = OrderDetailSerializer(sample_order).data
    assert data['subtotal'] == '240.00'
    assert data['discount_amount'] == '0.00'
    assert data['total'] == '248.50'


@pytest.mark.django_db
def test_order_detail_serializer_handles_order_without_items_or_discount(sample_customer):
    order = Order.objects.create(customer=sample_customer, shipping_fee=Decimal('5.00'))
    data = OrderDetailSerializer(order).data
    assert data['discount'] is None
    assert data['items'] == []
    assert data['subtotal'] == '0.00'
    assert data['discount_amount'] == '0.00'
    assert data['total'] == '5.00'


@pytest.mark.django_db
def test_list_and_retrieve_products(api_client, sample_product):
    list_resp = api_client.get(reverse('product-list-create'))
    assert list_resp.status_code == 200
    assert len(list_resp.data) == 1
    assert list_resp.data[0]['sku'] == 'SKU-100'

    detail_resp = api_client.get(reverse('product-detail', args=[sample_product.id]))
    assert detail_resp.status_code == 200
    assert detail_resp.data['name'] == 'Mechanical Keyboard'
    assert detail_resp.data['unit_price'] == '120.00'

    missing_resp = api_client.get(reverse('product-detail', args=[999999]))
    assert missing_resp.status_code == 404


@pytest.mark.django_db
def test_create_product_and_validation_errors(api_client):
    create_resp = api_client.post(
        reverse('product-list-create'),
        {
            'sku': 'SKU-200',
            'name': 'USB-C Hub',
            'unit_price': '49.99',
            'stock_quantity': 40,
        },
        format='json',
    )
    assert create_resp.status_code == 201
    assert create_resp.data['sku'] == 'SKU-200'
    assert Product.objects.filter(sku='SKU-200').exists()

    dup_resp = api_client.post(
        reverse('product-list-create'),
        {
            'sku': 'SKU-200',
            'name': 'Duplicate Hub',
            'unit_price': '39.99',
            'stock_quantity': 10,
        },
        format='json',
    )
    assert dup_resp.status_code == 400
    assert 'sku' in dup_resp.data

    invalid_resp = api_client.post(
        reverse('product-list-create'),
        {'sku': 'SKU-300', 'name': 'Free? No negative', 'unit_price': '-10.00'},
        format='json',
    )
    assert invalid_resp.status_code == 400
    assert 'unit_price' in invalid_resp.data


@pytest.mark.django_db
def test_list_and_retrieve_orders(api_client, sample_order, sample_customer, sample_product):
    list_resp = api_client.get(reverse('order-list'))
    assert list_resp.status_code == 200
    assert len(list_resp.data) == 1
    row = list_resp.data[0]
    assert row['id'] == sample_order.id
    assert row['customer_name'] == sample_customer.name
    assert row['discount_code'] == 'WELCOME10'
    assert row['item_count'] == 2
    assert row['total'] == '224.50'

    detail_resp = api_client.get(reverse('order-detail', args=[sample_order.id]))
    assert detail_resp.status_code == 200
    body = detail_resp.data
    assert body['id'] == sample_order.id
    assert body['customer']['email'] == sample_customer.email
    assert body['discount']['code'] == 'WELCOME10'
    assert body['metadata'] == {'channel': 'web'}
    assert len(body['items']) == 1
    assert body['items'][0]['product_sku'] == sample_product.sku
    assert body['subtotal'] == '240.00'
    assert body['discount_amount'] == '24.00'
    assert body['total'] == '224.50'

    missing_resp = api_client.get(reverse('order-detail', args=[999999]))
    assert missing_resp.status_code == 404


@pytest.mark.django_db
def test_seed_benchmark_creates_expected_records():
    out = StringIO()
    call_command('seed_benchmark', stdout=out)

    assert Customer.objects.count() == 2
    assert Product.objects.count() == 4
    assert Discount.objects.count() == 3
    assert Order.objects.count() == 3
    assert OrderItem.objects.count() == 3

    output = out.getvalue()
    assert 'customers: 2 created, 0 updated' in output
    assert 'products: 4 created, 0 updated' in output
    assert 'discounts: 3 created, 0 updated' in output
    assert 'orders: 3 created, 0 updated' in output
    assert 'order_items: 3 created, 0 updated, 0 deleted' in output


@pytest.mark.django_db
def test_seed_benchmark_is_idempotent():
    call_command('seed_benchmark', stdout=StringIO())
    first_ids = {
        'customers': list(Customer.objects.values_list('id', flat=True)),
        'products': list(Product.objects.values_list('id', flat=True)),
        'discounts': list(Discount.objects.values_list('id', flat=True)),
        'orders': list(Order.objects.values_list('id', flat=True)),
        'order_items': list(OrderItem.objects.values_list('id', flat=True)),
    }

    out = StringIO()
    call_command('seed_benchmark', stdout=out)

    assert first_ids == {
        'customers': list(Customer.objects.values_list('id', flat=True)),
        'products': list(Product.objects.values_list('id', flat=True)),
        'discounts': list(Discount.objects.values_list('id', flat=True)),
        'orders': list(Order.objects.values_list('id', flat=True)),
        'order_items': list(OrderItem.objects.values_list('id', flat=True)),
    }
    output = out.getvalue()
    assert 'customers: 0 created, 2 updated' in output
    assert 'products: 0 created, 4 updated' in output
    assert 'discounts: 0 created, 3 updated' in output
    assert 'orders: 0 created, 3 updated' in output
    assert 'order_items: 0 created, 3 updated, 0 deleted' in output


@pytest.mark.django_db
def test_seed_benchmark_reconciles_modified_records():
    call_command('seed_benchmark', stdout=StringIO())

    customer = Customer.objects.get(email='ada@example.com')
    customer.name = 'Modified Name'
    customer.save()

    product = Product.objects.get(sku='SKU-KB-100')
    product.unit_price = Decimal('999.99')
    product.stock_quantity = 0
    product.save()

    discount = Discount.objects.get(code='HOLIDAY15')
    discount.is_active = False
    discount.save()

    order = Order.objects.get(metadata__seed_key='order-empty-no-discount')
    order.status = Order.STATUS_CANCELLED
    order.shipping_fee = Decimal('50.00')
    order.save()

    item = OrderItem.objects.get(
        order__metadata__seed_key='order-normal-discounted',
        product__sku='SKU-KB-100',
    )
    item.quantity = 9
    item.save()

    call_command('seed_benchmark', stdout=StringIO())

    customer.refresh_from_db()
    product.refresh_from_db()
    discount.refresh_from_db()
    order.refresh_from_db()
    item.refresh_from_db()

    assert customer.name == 'Ada Lovelace'
    assert product.unit_price == Decimal('120.00')
    assert product.stock_quantity == 15
    assert discount.is_active is True
    assert order.status == Order.STATUS_PENDING
    assert order.shipping_fee == Decimal('0.00')
    assert item.quantity == 2
    assert Customer.objects.count() == 2
    assert Product.objects.count() == 4
    assert Discount.objects.count() == 3
    assert Order.objects.count() == 3
    assert OrderItem.objects.count() == 3


@pytest.mark.django_db
def test_seed_benchmark_supports_documented_future_scenarios():
    call_command('seed_benchmark', stdout=StringIO())

    empty_order = Order.objects.get(metadata__seed_key='order-empty-no-discount')
    assert empty_order.items.count() == 0
    assert empty_order.discount is None
    assert 'address' not in empty_order.metadata

    standard_order = Order.objects.get(
        metadata__seed_key='order-standard-no-discount'
    )
    assert standard_order.items.count() == 1
    assert standard_order.discount is None

    normal_order = Order.objects.get(metadata__seed_key='order-normal-discounted')
    assert normal_order.discount.code == 'WELCOME10'
    assert normal_order.metadata['address']['postal_code'] == 'SW1A 1AA'
    assert normal_order.items.count() == 2

    assert Discount.objects.filter(is_active=True).count() == 2
    assert Discount.objects.filter(code='EXPIRED20', is_active=False).exists()
    assert Product.objects.filter(sku='SKU-KB-100').exists()
    assert Product.objects.filter(sku='SKU-MSE-300', stock_quantity=0).exists()
    assert not Product.objects.filter(pk=999999).exists()
    assert all(item.quantity >= 1 for item in OrderItem.objects.all())

    cases_path = Path(__file__).resolve().parent.parent / 'benchmark' / 'cases.json'
    payload = json.loads(cases_path.read_text(encoding='utf-8'))
    assert len(payload['cases']) == 10
    assert {case['id'] for case in payload['cases']} == {
        f'BUG-{i:02d}' for i in range(1, 11)
    }
    assert all(case['status'] == 'planned' for case in payload['cases'])
    fake_secret_cases = [
        case['id'] for case in payload['cases'] if case['contains_fake_secret']
    ]
    assert fake_secret_cases == ['BUG-10']
    assert len(payload['negative_controls']) == 3


@pytest.mark.django_db
def test_seed_benchmark_removes_obsolete_order_items():
    call_command('seed_benchmark', stdout=StringIO())

    empty_order = Order.objects.get(metadata__seed_key='order-empty-no-discount')
    normal_order = Order.objects.get(metadata__seed_key='order-normal-discounted')
    mouse = Product.objects.get(sku='SKU-MSE-300')

    OrderItem.objects.create(
        order=empty_order,
        product=mouse,
        quantity=1,
        unit_price=mouse.unit_price,
    )
    OrderItem.objects.create(
        order=normal_order,
        product=mouse,
        quantity=3,
        unit_price=mouse.unit_price,
    )
    assert OrderItem.objects.count() == 5

    out = StringIO()
    call_command('seed_benchmark', stdout=out)

    assert 'order_items: 0 created, 3 updated, 2 deleted' in out.getvalue()
    assert empty_order.items.count() == 0
    assert list(normal_order.items.values_list('product__sku', flat=True)) == [
        'SKU-KB-100',
        'SKU-HUB-200',
    ]
    assert OrderItem.objects.count() == 3


@pytest.mark.django_db
def test_seed_benchmark_rejects_duplicate_seed_keys():
    call_command('seed_benchmark', stdout=StringIO())

    customer = Customer.objects.get(email='grace@example.com')
    customer.name = 'Should Roll Back'
    customer.save()

    Order.objects.create(
        customer=customer,
        status=Order.STATUS_PENDING,
        metadata={'seed_key': 'order-empty-no-discount', 'channel': 'duplicate'},
    )

    with pytest.raises(CommandError, match='order-empty-no-discount'):
        call_command('seed_benchmark', stdout=StringIO())

    customer.refresh_from_db()
    assert customer.name == 'Should Roll Back'
    assert Order.objects.filter(metadata__seed_key='order-empty-no-discount').count() == 2


@pytest.mark.django_db
def test_order_item_unique_constraint_rejects_duplicate_order_product(
    sample_order, sample_product
):
    with pytest.raises(IntegrityError):
        OrderItem.objects.create(
            order=sample_order,
            product=sample_product,
            quantity=1,
            unit_price=Decimal('120.00'),
        )


@pytest.mark.django_db(transaction=True)
def test_bug_09_payload_rolls_back_entire_batch_on_duplicate_sku():
    call_command('seed_benchmark', stdout=StringIO())

    cases_path = Path(__file__).resolve().parent.parent / 'benchmark' / 'cases.json'
    payload = json.loads(cases_path.read_text(encoding='utf-8'))
    bug_09 = next(case for case in payload['cases'] if case['id'] == 'BUG-09')
    products_batch = bug_09['reproduction_request']['body']['products']

    assert len(products_batch) == 2
    first_sku = products_batch[0]['sku']
    duplicate_sku = products_batch[1]['sku']
    assert not Product.objects.filter(sku=first_sku).exists()
    assert Product.objects.filter(sku=duplicate_sku).exists()

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            for entry in products_batch:
                Product.objects.create(
                    sku=entry['sku'],
                    name=entry['name'],
                    unit_price=Decimal(entry['unit_price']),
                    stock_quantity=entry['stock_quantity'],
                )

    assert not Product.objects.filter(sku=first_sku).exists()
    assert Product.objects.filter(sku=duplicate_sku).count() == 1
    assert Product.objects.count() == 4
