# Changelog

## 0.9.6

- Rows with six columns or more inside a form show three fields side by side at every width. On a wide screen they were still one long line.
- The select-all box of a bulk bar works outside a list table too.
- A search box with a "+" or a pencil on a form keeps its full width. It was squeezed in beside its label.
- No API changes and no migrations.

## 0.9.5

- On a phone, the rows inside a form show three fields side by side, not one per line. The first field, long text and lookups keep the whole line. Rows with six columns or more also do this on a tablet or a small laptop, where they used to be squeezed or scroll sideways.
- On a phone, the bar for ticked rows has the count on one line and the buttons on the next. It is also after the last row, once something is ticked.
- Buttons on a card go to a second line when they do not fit, instead of past its edge.
- In a form row, the label of a field with a "+" is above the box, not beside it.
- Notifications are kept in the app. Each user has a page at `/notifications/` with their own, can delete one or all of them, and each is deleted by itself after 30 days (`BPWA_NOTIFICATION_DAYS`). People with no device set up get them too.
- A bell for the top bar with the number of new ones: `BLOX_TOPBAR_INCLUDES = ['bpwa/bell.html']`. The setting takes any template.
- `/settings/` leaves out the device sections until push keys are set.
- A user named twice in `recipients()` is sent one notification, not two.
- If you use `bpwa`, run `migrate`: it adds one table.

## 0.9.4

- Detail, create, edit and delete pages show their path at the top: Customers › Acme › Orders › 1042. Set `crumb_parent = "customer"` on a screen to put its records under their parent. Without it the path starts at the sidebar entry. No migrations.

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
