from django.contrib import admin

from .models import Customer, Discount, Order, OrderItem, Product

admin.site.register(Customer)
admin.site.register(Product)
admin.site.register(Discount)
admin.site.register(Order)
admin.site.register(OrderItem)
