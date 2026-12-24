"""Line icons for the sidebar.

Inline SVG rather than an icon font or sprite file: the UI already draws its
row actions this way, and a font would be a second network request that, when
it fails, leaves boxes where the nav used to be.

One drawing style throughout -- 24x24 box, no fill, round caps and joins --
because icons from two different sets side by side is more obviously wrong
than no icons at all. Stroke width and colour come from the CSS, so an icon
follows its link's colour without being told.

These are deliberately generic. A name like "cart" or "calendar" says what the
picture is, never what an app uses it for; the mapping from screen to icon is
the app's, on its nav Items.
"""

ICONS = {
    "dot": '<circle cx="12" cy="12" r="3.5"/>',
    "grid": (
        '<rect x="3" y="3" width="7" height="7" rx="1.5"/>'
        '<rect x="14" y="3" width="7" height="7" rx="1.5"/>'
        '<rect x="3" y="14" width="7" height="7" rx="1.5"/>'
        '<rect x="14" y="14" width="7" height="7" rx="1.5"/>'
    ),
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    "file": '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/>',
    "clipboard": (
        '<rect x="9" y="2.5" width="6" height="4" rx="1"/>'
        '<path d="M9 4.5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-12a2 2 0 0 0-2-2h-2"/>'
        '<path d="M9 11h6M9 15h4"/>'
    ),
    "cart": (
        '<circle cx="9.5" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/>'
        '<path d="M2 3h3l2.4 11.4a2 2 0 0 0 2 1.6h7.6a2 2 0 0 0 2-1.6L21 7H6"/>'
    ),
    "calendar": (
        '<rect x="3" y="5" width="18" height="16" rx="2"/>'
        '<path d="M3 10h18"/><path d="M8 3v4M16 3v4"/>'
    ),
    "users": (
        '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/>'
        '<path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>'
    ),
    "user": '<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
    "badge": (
        '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/>'
        '<path d="M5.8 16.5a3.4 3.4 0 0 1 6.4 0"/><path d="M15 9h4M15 13h4"/>'
    ),
    "cash": (
        '<rect x="2" y="6" width="20" height="12" rx="2"/><circle cx="12" cy="12" r="2.5"/>'
        '<path d="M6 12h.01M18 12h.01"/>'
    ),
    "box": (
        '<path d="M21 8v8a2 2 0 0 1-1 1.73l-7 4a2 2 0 0 1-2 0l-7-4A2 2 0 0 1 3 16V8a2 2 0 0 1 1-1.73'
        'l7-4a2 2 0 0 1 2 0l7 4A2 2 0 0 1 21 8Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>'
    ),
    "layers": '<path d="m12 2 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5"/><path d="m3 17 9 5 9-5"/>',
    "transfer": '<path d="M3 8h14"/><path d="m13 4 4 4-4 4"/><path d="M21 16H7"/><path d="m11 12-4 4 4 4"/>',
    "truck": (
        '<rect x="2.5" y="6" width="11.5" height="10" rx="1.5"/>'
        '<path d="M14 9.5h3.6L21 13v3h-7z"/><circle cx="7" cy="18" r="2"/><circle cx="17.5" cy="18" r="2"/>'
    ),
    "building": (
        '<path d="M4 21V5a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v16"/><path d="M14 9h4a2 2 0 0 1 2 2v10"/>'
        '<path d="M2 21h20"/><path d="M8 7h2M8 11h2M8 15h2"/>'
    ),
    "tag": (
        '<path d="M12.6 3H5a2 2 0 0 0-2 2v7.6a2 2 0 0 0 .6 1.4l7.4 7.4a2 2 0 0 0 2.8 0l7.6-7.6'
        'a2 2 0 0 0 0-2.8L14 3.6A2 2 0 0 0 12.6 3Z"/><circle cx="8" cy="8" r="1.4"/>'
    ),
    "chart": '<path d="M3 3v18h18"/><path d="M7 15l4-5 3 3 5-7"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "gear": (
        '<circle cx="12" cy="12" r="3"/>'
        '<path d="M19.5 12a7.5 7.5 0 0 0-.1-1.2l2-1.6-2-3.4-2.4 1a7.5 7.5 0 0 0-2-1.2L14.6 3h-4'
        'l-.4 2.6a7.5 7.5 0 0 0-2 1.2l-2.4-1-2 3.4 2 1.6a7.5 7.5 0 0 0 0 2.4l-2 1.6 2 3.4 2.4-1'
        'a7.5 7.5 0 0 0 2 1.2l.4 2.6h4l.4-2.6a7.5 7.5 0 0 0 2-1.2l2.4 1 2-3.4-2-1.6c.06-.4.1-.8.1-1.2Z"/>'
    ),
}

#: What an entry with no `icon` gets. A nav where some rows have an icon and
#: some have blank space reads as broken rather than as sparse, so every row
#: gets something and the column stays aligned.
DEFAULT_ICON = "dot"
