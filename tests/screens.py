"""The few screens the tests open, over Django's own User model."""

from django.contrib.auth import get_user_model

from bcore.views import BloxAccess, BloxDetailView, BloxListView, BloxLookup

User = get_user_model()


class UserList(BloxAccess, BloxListView):
    model = User
    open_to_all = True
    columns = ["username"]
    ordering = "username"
    detail_url_name = "user_detail"


class UserDetail(BloxAccess, BloxDetailView):
    model = User
    open_to_all = True
    columns = ["username"]


class MaterialLookup(BloxLookup):
    model = User
    open_to_all = True
    url_name = "material_lookup"
    search_fields = ["username"]
