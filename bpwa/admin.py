"""Subscriptions and delivery history in the admin.

Read-mostly. A subscription cannot be created here -- only a browser can make
one -- so the add form is off; deleting is left on, because revoking a device
by hand is a real thing to need.
"""

from django.contrib import admin

from .models import PushDelivery, PushSubscription


@admin.register(PushSubscription)
class PushSubscriptionAdmin(admin.ModelAdmin):
    list_display = ["user", "service", "user_agent", "last_seen"]
    list_filter = ["last_seen"]
    search_fields = ["user__username", "user_agent", "endpoint"]
    readonly_fields = ["endpoint", "p256dh", "auth", "user_agent", "created", "last_seen"]

    def has_add_permission(self, request):
        return False


@admin.register(PushDelivery)
class PushDeliveryAdmin(admin.ModelAdmin):
    list_display = ["created", "notification", "user", "status", "title"]
    list_filter = ["status", "notification", "created"]
    search_fields = ["title", "body", "detail", "user__username"]
    readonly_fields = [f.name for f in PushDelivery._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        # A record of what was sent is worth nothing if it can be edited.
        return False
