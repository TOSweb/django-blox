"""A project with all three apps, for running the tests."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

SECRET_KEY = "tests-only"
ROOT_URLCONF = "tests.urls"
# DEFAULT_AUTO_FIELD is left out on purpose: many older projects do not set it.
USE_TZ = True

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "bcore",
    "brich",
    "bpwa",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "bcore.history.HistoryMiddleware",
]

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "bcore.context.nav",
        "bcore.context.theme",
        "bcore.context.includes",
        "bpwa.context.pwa",
    ]},
}]

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "media/"

# The default hasher is slow on purpose, and most tests make a user.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = LOGIN_URL

BPWA_NAME = "Test app"
BPWA_SHORT_NAME = "Test"
BPWA_BASE_TEMPLATE = "blox/base.html"
BPWA_PRECACHE = ["bcore/fonts/inter-latin-var.woff2"]
BLOX_HEAD_INCLUDES = ["bpwa/head.html"]
BLOX_BODY_INCLUDES = ["bpwa/install.html", "bpwa/subscribe.html", "bpwa/device.html"]

# The "turn on notifications" card is drawn only when there is a public key.
# Its private half was thrown away; nothing here sends a real push.
BPWA_PUSH = {"default": {
    "BACKEND": "bpwa.push.ConsoleBackend",
    "VAPID_PUBLIC_KEY": "BGx6eHuNlsMcokODmgAKYOTtv6tPETgGwigtiTglJykBqQjTTm7-IRECZ1Pj7MoJ94U-9mU_IeFneP2t77EyTAY",
}}
