from rest_framework import generics

from .models import Order, Product
from .serializers import OrderDetailSerializer, OrderSerializer, ProductSerializer


class ProductListCreateView(generics.ListCreateAPIView):
    queryset = Product.objects.all()
    serializer_class = ProductSerializer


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
