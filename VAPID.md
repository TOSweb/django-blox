# VAPID push keys

Web push needs one EC P-256 key pair per environment. The public key is served
to the browser and is what a subscription is made against; the private key signs
every push request and is a secret.

```bash
python manage.py bpwa_vapid
```

One run prints both halves: the settings block carrying the public key, then
the `VAPID_PRIVATE_KEY=` line for `.env`. It runs no system checks, so it works
on a project that `bpwa.E003` is currently failing — which is every project
that has not been given its keys yet.

There is no separate command for the public key: it is computed from the
private one, so a public key from another run will not pair with it.

**Generate once per environment, on the machine that will hold that
environment's private key.** Development and production get different pairs. A
subscription belongs to an origin, so `localhost` and the live domain are
separate sets of rows and the two pairs never meet.

---

## Development

### No keys

Leave `BPWA_PUSH` unset. `bpwa.push.ConsoleBackend` is the default and prints
each push to the runserver output. Nothing is delivered; no keys exist.

### With the browser permission flow

Needed only to test subscribe / unsubscribe in a real browser.

1. Generate a development pair on your own machine:

   ```bash
   python manage.py bpwa_vapid
   ```

2. Paste the public key into the development settings:

   ```python
   from decouple import config

   VAPID_PRIVATE_KEY = config('VAPID_PRIVATE_KEY', default='')

   BPWA_PUSH = {
       'default': {
           'BACKEND': (
               'bpwa.push.WebPushBackend'
               if VAPID_PRIVATE_KEY
               else 'bpwa.push.ConsoleBackend'
           ),
           'VAPID_PUBLIC_KEY': '<development public key>',
           'VAPID_PRIVATE_KEY': VAPID_PRIVATE_KEY,
           'VAPID_CLAIMS': {'sub': 'mailto:you@example.com'},
       },
   }
   ```

3. To send for real from a development machine, put the private key in `.env`
   beside `manage.py`. Leave it out and pushes print to the console instead:

   ```
   VAPID_PRIVATE_KEY=<development private key>
   ```

4. Verify:

   ```bash
   python manage.py check
   python manage.py bpwa_push <username>
   ```

### Rules

- Never copy a production key onto a developer machine, into `.env.example`, a
  fixture or a test.
- `.env` must be in `.gitignore`.
- Push requires HTTPS except on `localhost`. Use `localhost`, not a LAN IP.

---

## Production

### 1. Generate on the production side

Run on the production host, or on whichever machine loads that environment's
secret store. Not on a developer machine, and not on a CI runner that keeps
command output in its build log.

```bash
python manage.py bpwa_vapid
```

The private key must not travel through chat, email, a ticket, or a shell
history file on any other machine.

### 2. Store each half

| Key | Where it goes |
|---|---|
| `VAPID_PUBLIC_KEY` | Production settings, committed. It is public — the browser receives it in the page source. |
| `VAPID_PRIVATE_KEY` | Environment variable from the platform's secret store, or `.env` on the server. Never committed, never in an image layer, never in a build log. |

- `.env` on the server: `chmod 600`, owned by the application user, written
  there rather than copied from anywhere.
- Grant read access to the application role and the deploy role only.
- Do not pass the key as a command-line argument — it is visible in `ps` and in
  shell history.
- Do not log it, echo it, or put it in an error message or Sentry context.

### 3. Configure

```python
from decouple import config

BPWA_PUSH = {
    'default': {
        'BACKEND': 'bpwa.push.WebPushBackend',
        'VAPID_PUBLIC_KEY': '<production public key>',
        'VAPID_PRIVATE_KEY': config('VAPID_PRIVATE_KEY'),
        'VAPID_CLAIMS': {'sub': 'mailto:ops@example.com'},
        'TTL': 14400,
        'TIMEOUT': 10,
    },
}
```

- `BACKEND` is `WebPushBackend` outright. No environment-dependent switch: a
  production deployment that quietly falls back to the console backend delivers
  nothing and reports nothing.
- No `default=` on `config('VAPID_PRIVATE_KEY')`. Missing, it raises
  `UndefinedValueError` and stops the boot.
- `VAPID_CLAIMS['sub']` is required and must be a real `mailto:` or `https:`
  URL — the push service uses it to reach whoever runs the server, and answers
  `401` for anything else. An `https:` URL works if you would rather not
  publish an address.
- `TTL` is seconds the push service holds a message for a device that is off.

### 4. Verify before release

```bash
python manage.py check              # bpwa.E003 fails on a bad key or claim
python manage.py bpwa_push <username>
```

`check` exits 0 with warnings present — read the output, not the exit code.

### Failures

| Symptom | Cause |
|---|---|
| Every send fails at once | `VAPID_PRIVATE_KEY` missing or empty |
| `subscribe()` throws `InvalidCharacterError` in the browser | `VAPID_PUBLIC_KEY` missing, or not a 65-byte uncompressed P-256 point |
| Push service returns `401` | `sub` is not `mailto:` or `https:`, or the key pair does not match the subscription |
| Push service returns `413` | Payload over 4096 bytes encrypted |
| `404` / `410` | Subscription is dead; `bpwa` deletes the row |
| `config()` reads nothing from `.env` | The line has an `export ` prefix, or `.env` is not beside the settings module — decouple splits on the first `=` and walks up from the settings module to find the file |

---

## Rotation

Replacing a pair permanently kills every subscription made against it — a
browser cannot re-key itself. Rotate only on compromise of the private key.

1. Generate a new pair and replace both halves for that environment.
2. Deploy.
3. Delete the stale subscriptions:

   ```bash
   python manage.py shell -c "from bpwa.models import PushSubscription; PushSubscription.objects.all().delete()"
   ```

4. Users re-enable from the in-app prompt. No announcement is needed: the
   browser reports a subscription made against the old key as `off`, and
   `enable()` replaces it.
