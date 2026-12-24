from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.urls import include, path

from bcore.views import BloxLoginView, BloxWelcomeView

from . import screens

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("bpwa.urls")),
    path("login/", BloxLoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("welcome/", BloxWelcomeView.as_view(app_label="shop"), name="welcome"),
    path("", screens.UserList.as_view(), name="home"),
    path("users/", screens.UserList.as_view(), name="user_list"),
    path("users/<int:pk>/", screens.UserDetail.as_view(), name="user_detail"),
    path("lookup/material/", screens.MaterialLookup.as_view(), name="material_lookup"),
]
