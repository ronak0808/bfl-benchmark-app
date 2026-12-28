from django.urls import path

from .views import (
    ActiveDiscountView,
    OrderChargeView,
    OrderDetailView,
    OrderDiscountSummaryView,
    OrderListView,
    OrderPrimaryItemView,
    OrderShippingLabelView,
    OrderTotalView,
    OrderUnitAverageView,
    ProductBulkRegisterView,
    ProductDetailView,
    ProductListCreateView,
    ProductStockView,
)

urlpatterns = [
    path('products/', ProductListCreateView.as_view(), name='product-list-create'),
    path(
        'products/bulk-register/',
        ProductBulkRegisterView.as_view(),
        name='product-bulk-register',
    ),
    path('products/<int:pk>/', ProductDetailView.as_view(), name='product-detail'),
    path(
        'products/<int:pk>/stock/',
        ProductStockView.as_view(),
        name='product-stock',
    ),
    path(
        'discounts/active/',
        ActiveDiscountView.as_view(),
        name='discount-active',
    ),
    path('orders/', OrderListView.as_view(), name='order-list'),
    path('orders/<int:pk>/', OrderDetailView.as_view(), name='order-detail'),
    path(
        'orders/<int:pk>/unit-average/',
        OrderUnitAverageView.as_view(),
        name='order-unit-average',
    ),
    path(
        'orders/<int:pk>/shipping-label/',
        OrderShippingLabelView.as_view(),
        name='order-shipping-label',
    ),
    path(
        'orders/<int:pk>/discount-summary/',
        OrderDiscountSummaryView.as_view(),
        name='order-discount-summary',
    ),
    path(
        'orders/<int:pk>/primary-item/',
        OrderPrimaryItemView.as_view(),
        name='order-primary-item',
    ),
    path(
        'orders/<int:pk>/total/',
        OrderTotalView.as_view(),
        name='order-total',
    ),
    path(
        'orders/<int:pk>/charge/',
        OrderChargeView.as_view(),
        name='order-charge',
    ),
]
