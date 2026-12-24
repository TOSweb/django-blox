"""Generate the icon set a manifest needs.

A placeholder, not a design: the point is that a fresh project is installable
on the first run. Chrome refuses to offer installation without a 192px icon
and reports nothing when it declines, so "no icons yet" and "the PWA is
broken" look identical from the browser.

Replace the files with real artwork when there is any. The names are what
BPWA_ICONS points at, so nothing else has to change.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from bpwa import conf

#: Fonts to try before falling back to Pillow's bundled one, which is legible
#: but plain. First hit wins.
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "C:/Windows/Fonts/segoeuib.ttf",
]


class Command(BaseCommand):
    help = "Write placeholder PWA icons into a static directory."

    def add_arguments(self, parser):
        parser.add_argument(
            "--out",
            help="Directory to write into. Defaults to <STATICFILES_DIRS[0]>/icons.",
        )
        parser.add_argument(
            "--text",
            help="Letters to draw. Defaults to the initials of BPWA_SHORT_NAME.",
        )
        parser.add_argument("--bg", help="Background colour, e.g. '#4f46e5'.")
        parser.add_argument("--fg", default="#ffffff", help="Letter colour.")
        parser.add_argument(
            "--force",
            action="store_true",
            help="Overwrite existing files. Without it, real artwork is left alone.",
        )

    def handle(self, *args, **options):
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            # Imported here, not at module scope: Pillow is needed for this
            # one command and nothing else in bpwa, and making the whole app
            # depend on it would be a lie about what it costs to install.
            raise CommandError(
                "Pillow is required to generate icons: pip install pillow"
            )

        out = Path(options["out"]) if options["out"] else self.default_out()
        out.mkdir(parents=True, exist_ok=True)

        text = options["text"] or self.initials(conf.short_name())
        bg = options["bg"] or self.default_bg()
        fg = options["fg"]

        # Two shapes. A rounded square for 'any', which platforms place as
        # given; a full bleed square for 'maskable', which Android crops to
        # whatever shape the launcher uses -- rounded corners there would be
        # cropped twice and come out visibly chewed.
        plan = [
            ("icon-192.png", 192, True),
            ("icon-512.png", 512, True),
            ("icon-maskable-512.png", 512, False),
        ]

        written = 0
        for filename, size, rounded in plan:
            target = out / filename
            if target.exists() and not options["force"]:
                self.stdout.write(f"  kept    {target} (exists; --force to replace)")
                continue

            image = self.draw(
                Image, ImageDraw, ImageFont, size, rounded, text, bg, fg
            )
            image.save(target, "PNG", optimize=True)
            self.stdout.write(self.style.SUCCESS(f"  wrote   {target}"))
            written += 1

        if written:
            self.stdout.write(
                "\nRun 'manage.py check' to confirm the manifest can find them."
            )

    def default_out(self):
        dirs = list(getattr(settings, "STATICFILES_DIRS", []))
        if not dirs:
            raise CommandError(
                "No STATICFILES_DIRS to write into. Pass --out explicitly."
            )
        return Path(dirs[0]) / "icons"

    def default_bg(self):
        """The theme accent, so the icon matches the app it opens."""
        theme = conf.blox_theme()
        return theme.light_accent if theme else "#4f46e5"

    def initials(self, name):
        """Up to two letters. Three in a 192px square is unreadable on a phone."""
        words = [w for w in name.replace("-", " ").split() if w]
        if len(words) >= 2:
            return (words[0][0] + words[1][0]).upper()
        return (words[0][:2] if words else "AP").upper()

    def font(self, ImageFont, px):
        for path in FONT_CANDIDATES:
            if Path(path).exists():
                try:
                    return ImageFont.truetype(path, px)
                except OSError:
                    continue
        # Pillow's bundled font. Scalable since 10.1; on anything older this
        # raises and the command says so rather than drawing 10px letters
        # into a 512px square.
        return ImageFont.load_default(size=px)

    def draw(self, Image, ImageDraw, ImageFont, size, rounded, text, bg, fg):
        image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        pen = ImageDraw.Draw(image)

        if rounded:
            pen.rounded_rectangle(
                [0, 0, size - 1, size - 1], radius=int(size * 0.22), fill=bg
            )
            # Half the square. Roomy, and the corners are the icon's own.
            cap = size * 0.5
        else:
            pen.rectangle([0, 0, size, size], fill=bg)
            # Android's safe zone is a circle across 80% of the icon, so
            # anything outside the middle 60% or so can be cropped away by a
            # launcher that masks aggressively.
            cap = size * 0.34

        font = self.font(ImageFont, int(cap))
        # anchor='mm' centres on the glyphs' own box rather than on the line
        # box, so a two letter cap does not sit high because of ascender room
        # nothing is using.
        pen.text((size / 2, size / 2), text, font=font, fill=fg, anchor="mm")
        return image
