from decimal import Decimal, ROUND_HALF_UP

from rest_framework import serializers

from .models import Customer, Discount, Order, OrderItem, Product

TWO_PLACES = Decimal('0.01')


def _quantize_money(value):
    return str(value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def _calculate_order_totals(order):
    subtotal = sum(
        (item.unit_price * item.quantity for item in order.items.all()),
        Decimal('0.00'),
    )
    discount_amount = Decimal('0.00')
    if order.discount is not None and order.discount.is_active:
        discount_amount = (
            subtotal * order.discount.percent_off / Decimal('100')
        ).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    total = max(subtotal - discount_amount, Decimal('0.00')) + order.shipping_fee
    return {
        'subtotal': _quantize_money(subtotal),
        'discount_amount': _quantize_money(discount_amount),
        'total': _quantize_money(total),
    }


class CustomerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Customer
        fields = ['id', 'name', 'email', 'created_at']
        read_only_fields = ['id', 'created_at']


class ProductSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = ['id', 'sku', 'name', 'unit_price', 'stock_quantity', 'created_at']
        read_only_fields = ['id', 'created_at']


class DiscountSerializer(serializers.ModelSerializer):
    class Meta:
        model = Discount
        fields = ['id', 'code', 'percent_off', 'is_active', 'created_at']
        read_only_fields = ['id', 'created_at']


class OrderItemSerializer(serializers.ModelSerializer):
    product_sku = serializers.CharField(source='product.sku', read_only=True)
    product_name = serializers.CharField(source='product.name', read_only=True)
    line_total = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = [
            'id',
            'product',
            'product_sku',
            'product_name',
            'quantity',
            'unit_price',
            'line_total',
        ]
        read_only_fields = ['id', 'product_sku', 'product_name', 'line_total']

    def get_line_total(self, obj):
        return _quantize_money(obj.unit_price * obj.quantity)


class OrderSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source='customer.name', read_only=True)
    discount_code = serializers.SerializerMethodField()
    item_count = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            'id',
            'customer',
            'customer_name',
            'discount',
            'discount_code',
            'status',
            'shipping_fee',
            'item_count',
            'total',
            'created_at',
        ]
        read_only_fields = fields

    def get_discount_code(self, obj):
        return obj.discount.code if obj.discount is not None else None

    def get_item_count(self, obj):
        return sum(item.quantity for item in obj.items.all())

    def get_total(self, obj):
        return _calculate_order_totals(obj)['total']


class OrderDetailSerializer(serializers.ModelSerializer):
    customer = CustomerSerializer(read_only=True)
    discount = DiscountSerializer(read_only=True)
    items = OrderItemSerializer(many=True, read_only=True)
    subtotal = serializers.SerializerMethodField()
    discount_amount = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            'id',
            'customer',
            'discount',
            'status',
            'shipping_fee',
            'metadata',
            'items',
            'subtotal',
            'discount_amount',
            'total',
            'created_at',
        ]
        read_only_fields = fields

    def get_subtotal(self, obj):
        return _calculate_order_totals(obj)['subtotal']

    def get_discount_amount(self, obj):
        return _calculate_order_totals(obj)['discount_amount']

    def get_total(self, obj):
        return _calculate_order_totals(obj)['total']
