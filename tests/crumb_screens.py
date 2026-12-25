"""Screens for the path tests, over Django's own models: a content type has permissions."""

from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.urls import path

from bcore.nav import BloxNav, Item
from bcore.views import (
    BloxAccess,
    BloxCreateView,
    BloxDeleteView,
    BloxDetailView,
    BloxListView,
    BloxUpdateView,
)

BOTH = ["Staff", "Member"]
TABS = [{"key": "perms", "label": "Permissions", "screen": "PermissionList", "via": "content_type"}]


class TypeList(BloxAccess, BloxListView):
    model = ContentType
    allow_groups = BOTH
    columns = ["model"]


class StaffType(BloxAccess, BloxDetailView):
    model = ContentType
    allow_groups = ["Staff"]
    columns = ["model"]
    tabs = TABS


class MemberType(BloxAccess, BloxDetailView):
    """A member's own page, for some of the records only."""

    model = ContentType
    allow_groups = ["Member"]
    columns = ["model"]
    tabs = TABS

    def get_queryset(self):
        return super().get_queryset().filter(app_label="auth")


class PermissionList(BloxAccess, BloxListView):
    model = Permission
    allow_groups = BOTH
    columns = ["name"]


class PermissionDetail(BloxAccess, BloxDetailView):
    model = Permission
    allow_groups = BOTH
    columns = ["name"]
    crumb_parent = "content_type"


class PermissionCreate(BloxAccess, BloxCreateView):
    model = Permission
    allow_groups = BOTH
    form_fields = ["name", "codename", "content_type"]
    prefill_fields = ["content_type"]


class PermissionUpdate(BloxAccess, BloxUpdateView):
    model = Permission
    allow_groups = BOTH
    form_fields = ["name"]


class PermissionDelete(BloxAccess, BloxDeleteView):
    model = Permission
    allow_groups = BOTH
    success_url_name = "types"


class Nav(BloxNav):
    items = [Item(TypeList, "Types", owns=[PermissionDetail, PermissionCreate, PermissionUpdate,
                                          PermissionDelete])]


urlpatterns = [
    path("types/", TypeList.as_view(), name="types"),
    path("staff/types/<int:pk>/", StaffType.as_view(), name="staff_type"),
    path("member/types/<int:pk>/", MemberType.as_view(), name="member_type"),
    path("perms/new/", PermissionCreate.as_view(), name="perm_new"),
    path("perms/<int:pk>/", PermissionDetail.as_view(), name="perm"),
    path("perms/<int:pk>/edit/", PermissionUpdate.as_view(), name="perm_edit"),
    path("perms/<int:pk>/delete/", PermissionDelete.as_view(), name="perm_delete"),
]
