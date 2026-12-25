"""PWA routes.

Mount at the site root:

    path('', include('bpwa.urls')),

A prefix works too -- the worker sends `Service-Worker-Allowed` so its scope
is not capped by where it is served from -- but the manifest and worker are
then two extra path segments deep for no gain.
"""

from django.urls import path

from . import views

urlpatterns = [
    path("manifest.webmanifest", views.manifest, name="bpwa_manifest"),
    path("sw.js", views.service_worker, name="bpwa_sw"),
    path("offline/", views.offline, name="bpwa_offline"),
    path("push/subscribe/", views.subscribe, name="bpwa_subscribe"),
    path("push/unsubscribe/", views.unsubscribe, name="bpwa_unsubscribe"),
    # Behind login, unlike the manifest and worker above: a user's own
    # messages, and their devices, notification kinds and capability switches.
    path("notifications/", views.Notifications.as_view(), name="bpwa_notifications"),
    path("settings/", views.AppSettings.as_view(), name="bpwa_settings"),
]
