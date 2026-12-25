# Changelog

## 0.9.3

- A locked lookup or multi-select field can no longer be typed in or changed on screen, looks locked, and has no "+". Saving always ignored the change; the page did not show that.

## 0.9.2

- A suggestion or lookup list no longer opens on a box you have already left: after typing and moving on quickly, or after its "+" popup filled the box. It covered the row below.
- Cancel is readable in dark mode.

## 0.9.1

- Works on Django 5.2 and 6.0 too. 0.9.0 asked for 6.1.
- No new migrations in projects that do not set `DEFAULT_AUTO_FIELD`.

## 0.9.0

First public release: `bcore`, `brich` and `bpwa`.
