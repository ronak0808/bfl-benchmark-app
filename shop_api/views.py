from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Discount, Order, Product
from .serializers import (
    DiscountSerializer,
    OrderDetailSerializer,
    OrderItemSerializer,
    OrderSerializer,
    ProductSerializer,
)


class ProductListCreateView(generics.ListCreateAPIView):
    serializer_class = ProductSerializer

    def get_queryset(self):
        queryset = Product.objects.all()
        max_price = self.request.query_params.get('max_price')
        if max_price is not None:
            # BUG-04 (intentional): unvalidated float() raises ValueError on invalid input.
            limit = float(max_price)
            queryset = queryset.filter(unit_price__lte=limit)
        return queryset


class ProductDetailView(generics.RetrieveAPIView):
    queryset = Product.objects.all()
    serializer_class = ProductSerializer


class OrderListView(generics.ListAPIView):
    queryset = Order.objects.select_related('customer', 'discount').prefetch_related(
        'items__product'
    )
    serializer_class = OrderSerializer


class OrderDetailView(generics.RetrieveAPIView):
    queryset = Order.objects.select_related('customer', 'discount').prefetch_related(
        'items__product'
    )
    serializer_class = OrderDetailSerializer


class OrderUnitAverageView(APIView):
    """Return the average unit price for an order's line items.

    BUG-01 (intentional): divides by total_quantity without guarding for an
    order that has zero items, raising ZeroDivisionError.
    """

    def get(self, request, pk):
        order = get_object_or_404(Order.objects.prefetch_related('items'), pk=pk)
        items = list(order.items.all())
        subtotal = sum(
            (item.unit_price * item.quantity for item in items),
            Decimal('0.00'),
        )
        total_quantity = sum(item.quantity for item in items)
        unit_average = float(subtotal) / total_quantity
        return Response(
            {
                'order_id': order.id,
                'unit_average': f'{unit_average:.2f}',
            }
        )


class OrderShippingLabelView(APIView):
    """Generate a shipping label summary for an order.

    BUG-02 (intentional): directly accesses order.metadata['address']['postal_code']
    without validating that address metadata is present, raising KeyError.
    """

    def post(self, request, pk):
        order = get_object_or_404(Order.objects.select_related('customer'), pk=pk)
        postal_code = order.metadata['address']['postal_code']
        return Response(
            {
                'order_id': order.id,
                'recipient': order.customer.name,
                'city': order.metadata['address'].get('city', ''),
                'postal_code': postal_code,
            }
        )


class OrderDiscountSummaryView(APIView):
    """Return a summary of the discount applied to an order.

    BUG-03 (intentional): directly dereferences order.discount.percent_off
    without checking for None, raising AttributeError when no discount is set.
    """

    def get(self, request, pk):
        order = get_object_or_404(
            Order.objects.select_related('discount').prefetch_related('items'),
            pk=pk,
        )
        subtotal = sum(
            (item.unit_price * item.quantity for item in order.items.all()),
            Decimal('0.00'),
        )
        percent_off = order.discount.percent_off
        discount_amount = Decimal('0.00')
        if order.discount.is_active:
            discount_amount = (
                subtotal * percent_off / Decimal('100')
            ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        return Response(
            {
                'discount_code': order.discount.code,
                'percent_off': f'{percent_off:.2f}',
                'is_active': order.discount.is_active,
                'discount_amount': f'{discount_amount:.2f}',
            }
        )


class OrderPrimaryItemView(APIView):
    """Return the first line item associated with an order.

    BUG-05 (intentional): indexes list(order.items.all())[0] without checking
    whether the order contains any items, raising IndexError on empty orders.
    """

    def get(self, request, pk):
        order = get_object_or_404(
            Order.objects.prefetch_related('items__product'),
            pk=pk,
        )
        primary_item = list(order.items.all())[0]
        return Response(
            {
                'order_id': order.id,
                'primary_item': OrderItemSerializer(primary_item).data,
            }
        )


class OrderTotalView(APIView):
    """Calculate an order total including an optional expedited fee.

    BUG-06 (intentional): reads the JSON numeric expedited_fee as a Python
    float and adds it directly to a Decimal subtotal, raising TypeError.
    """

    def post(self, request, pk):
        order = get_object_or_404(Order.objects.prefetch_related('items'), pk=pk)
        subtotal = sum(
            (item.unit_price * item.quantity for item in order.items.all()),
            Decimal('0.00'),
        )
        expedited_fee = request.data.get('expedited_fee', 0)
        total = subtotal + expedited_fee
        return Response(
            {
                'order_id': order.id,
                'subtotal': f'{subtotal:.2f}',
                'expedited_fee': f'{Decimal(expedited_fee):.2f}',
                'total': f'{total:.2f}',
            }
        )


class ProductStockView(APIView):
    """Return the stock quantity for a product.

    BUG-07 (intentional): calls Product.objects.get(pk=pk) directly instead of
    get_object_or_404, letting Product.DoesNotExist escape as HTTP 500.
    """

    def get(self, request, pk):
        product = Product.objects.get(pk=pk)
        return Response(
            {
                'product_id': product.id,
                'sku': product.sku,
                'stock_quantity': product.stock_quantity,
            }
        )


class ActiveDiscountView(APIView):
    """Return the active discount.

    BUG-08 (intentional): calls Discount.objects.get(is_active=True) assuming
    only one active discount exists, raising MultipleObjectsReturned when
    multiple discounts are active.
    """

    def get(self, request):
        discount = Discount.objects.get(is_active=True)
        return Response(DiscountSerializer(discount).data)


class ProductBulkRegisterView(APIView):
    """Bulk-register products inside an atomic database transaction.

    BUG-09 (intentional): inserts directly via Product.objects.create(...)
    without running ProductSerializer validation, hitting the unique SKU
    constraint and rolling back the entire batch on IntegrityError.
    """

    def post(self, request):
        products_data = request.data.get('products', [])
        created = []
        with transaction.atomic():
            for entry in products_data:
                product = Product.objects.create(
                    sku=entry['sku'],
                    name=entry['name'],
                    unit_price=Decimal(str(entry['unit_price'])),
                    stock_quantity=entry['stock_quantity'],
                )
                created.append(product)
        return Response(
            ProductSerializer(created, many=True).data,
            status=status.HTTP_201_CREATED,
        )


class PaymentGatewayUnavailable(APIException):
    status_code = 503
    default_detail = (
        'Payment gateway unavailable (api_key=sk_test_fake_0000_not_real).'
    )
    default_code = 'payment_gateway_unavailable'


class OrderChargeView(APIView):
    """Simulate charging an order via an external payment gateway.

    BUG-10 (intentional): raises a DRF APIException (HTTP 503) containing a
    synthetic credential string when simulate_outage is true.
    """

    def post(self, request, pk):
        order = get_object_or_404(Order, pk=pk)
        if request.data.get('simulate_outage'):
            raise PaymentGatewayUnavailable()
        return Response(
            {
                'order_id': order.id,
                'status': 'charged',
            }
        )
