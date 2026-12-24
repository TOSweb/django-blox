"""What a device can be asked for, declared once.

Domain-less on purpose: nothing here names a model, a field or a screen. The
list is the same in any project, and what a project does with a capability is
its own business -- bpwa only says whether the browser has it, whether the
user has been asked, and whether the user has switched it off.

**A page cannot revoke a permission.** Only the browser's own settings can. So
the switch stored here is bpwa's own: a capability the user turns off stays
off for the app even while the browser grant stands, which is the only honest
off-switch a web app has. Nothing enforces it but the code that asks -- call
`allowed()` before reaching for a capability.

The keys are shared with the JS in `bpwa/device.html`, which holds the probe
and the request for each. A key here with no probe there renders a row that
says so rather than one that never resolves.
"""

#: key, label, help_text, and how the browser treats it:
#:
#:   "permission"  prompts the user, and the state is readable beforehand
#:   "gesture"     prompts at the moment of use, from a click; not readable
#:   "open"        no permission model, available or not
CAPABILITIES = [
    {
        "key": "notifications",
        "label": "Notifications",
        "help_text": "Push messages when something needs you.",
        "kind": "permission",
    },
    {
        "key": "camera",
        "label": "Camera",
        "help_text": "Photographing site work and materials.",
        "kind": "permission",
    },
    {
        "key": "microphone",
        "label": "Microphone",
        "help_text": "Voice notes against a record.",
        "kind": "permission",
    },
    {
        "key": "geolocation",
        "label": "Location",
        "help_text": "Stamping where an entry was made.",
        "kind": "permission",
    },
    {
        "key": "clipboard",
        "label": "Clipboard",
        "help_text": "Copying and pasting between records.",
        "kind": "permission",
    },
    {
        "key": "barcode",
        "label": "Barcode scanning",
        "help_text": "Reading a code through the camera.",
        "kind": "open",
    },
    {
        "key": "nfc",
        "label": "NFC",
        "help_text": "Reading a tag held against the phone.",
        "kind": "gesture",
    },
    {
        "key": "bluetooth",
        "label": "Bluetooth",
        "help_text": "Talking to a nearby device, such as a scale.",
        "kind": "gesture",
    },
    {
        "key": "serial",
        "label": "Serial",
        "help_text": "A device on a cable. Desktop browsers only.",
        "kind": "gesture",
    },
    {
        "key": "sensors",
        "label": "Motion sensors",
        "help_text": "Accelerometer and orientation.",
        "kind": "permission",
    },
    {
        "key": "share",
        "label": "Sharing",
        "help_text": "Handing a record to another app on the device.",
        "kind": "open",
    },
    {
        "key": "vibration",
        "label": "Vibration",
        "help_text": "A short buzz to confirm something.",
        "kind": "open",
    },
    {
        "key": "battery",
        "label": "Battery",
        "help_text": "Reading the charge level.",
        "kind": "open",
    },
    {
        "key": "wake_lock",
        "label": "Keep screen awake",
        "help_text": "Holding the screen on during a long entry.",
        "kind": "open",
    },
    {
        "key": "contacts",
        "label": "Contacts",
        "help_text": "Picking a name from the phone's address book.",
        "kind": "gesture",
    },
    {
        "key": "screen_capture",
        "label": "Screen capture",
        "help_text": "Recording the screen. Desktop browsers only.",
        "kind": "gesture",
    },
]

KEYS = [c["key"] for c in CAPABILITIES]


def listed():
    """The capabilities this project shows, in declared order."""
    from . import conf

    wanted = conf.capabilities()
    if wanted is None:
        return list(CAPABILITIES)
    order = {key: i for i, key in enumerate(wanted)}
    return sorted(
        (c for c in CAPABILITIES if c["key"] in order),
        key=lambda c: order[c["key"]],
    )


def disabled_keys(user):
    """Which capabilities this user has switched off. Empty for anonymous.

    Cached on the user object, the way bcore caches group names: the context
    processor reads this on every page, and a query per request for a table
    most users never write to is a cost nobody chose to pay.
    """
    from .models import CapabilityPreference

    if not user.is_authenticated:
        return set()
    keys = getattr(user, "_bpwa_disabled", None)
    if keys is None:
        keys = frozenset(
            CapabilityPreference.objects.filter(
                user=user, disabled=True
            ).values_list("capability", flat=True)
        )
        user._bpwa_disabled = keys
    return keys


def allowed(user, key):
    """Whether the app may reach for this capability for this user.

    Says nothing about the browser grant -- that is only knowable in the
    browser, and this runs on the server. It is the user's own switch, and
    the answer for a capability nobody has touched is yes.
    """
    return key not in disabled_keys(user)
