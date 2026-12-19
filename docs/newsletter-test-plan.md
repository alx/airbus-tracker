# Newsletter signup — offline test plan (trk-66s)

Scope: the daily-digest signup form embedded in every generated aircraft page
(`scripts/processing/generate_aircraft_pages.py`, the `SHELL` template). The form
POSTs to a Formspree endpoint (`https://formspree.io/f/xjyrwwdg`).

This plan keeps verification **offline**: no live Formspree submission, no new
integration. It guards the form's *contract* so a template edit cannot silently
break subscription, spam control, or the unsubscribe/provenance notice.

## What is covered offline (automated)

`tests/test_generate_aircraft_pages.py::TestNewsletterForm` asserts, against the
`SHELL` template string (no network):

| Check | Why it matters |
|---|---|
| `action="https://formspree.io/f/xjyrwwdg"` + `method="POST"` | Subscriptions actually reach Formspree. |
| email input is `type="email"` and carries `required` | Browsers reject malformed/empty addresses client-side. |
| `_gotcha` honeypot present **and** `aria-hidden="true"` + `tabindex="-1"` | Spam control works and the trap is invisible/unreachable to real users. |
| hidden `_subject` and `source` fields present | Formspree routes/labels the submission and records the referring page. |
| note contains "Unsubscribe" and "ADS-B-derived" | Consent/transparency notice and data provenance stay on the page. |

Run with `make test`, or directly:

```bash
python3 -m unittest tests.test_generate_aircraft_pages -v
```

## What can only be verified live (out of scope here — needs a real submission)

These require an actual Formspree POST plus inbox access, so they are **not**
automated and must not be exercised by CI:

- **Receipt / confirmation email** — Formspree delivers the subscriber a
  confirmation (or the owner a notification). Verify once manually by submitting
  a test address and checking delivery.
- **Consent capture** — whether Formspree double opt-in is enabled is a Formspree
  dashboard setting, not visible in the page. Confirm in the dashboard.
- **Unsubscribe link** — the "unsubscribe any time" promise depends on a link
  present in the emails Formspree sends, not on the page. Verify in a received
  email.

## Known gap: no explicit consent checkbox

The current form has **no consent checkbox**. Consent is implied by the act of
submitting plus the unsubscribe/provenance note. Whether that satisfies the
applicable privacy regime (e.g. GDPR/ePrivacy for EU subscribers) is a product /
legal decision for the owner — this plan deliberately does not add a checkbox,
because that would be a new integration/behaviour change, not a test.

If an explicit checkbox is later required, add it to the `SHELL` form and extend
`TestNewsletterForm` with a matching assertion.