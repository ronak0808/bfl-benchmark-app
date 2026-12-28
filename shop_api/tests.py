from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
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
