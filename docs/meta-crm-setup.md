# Meta (Facebook) CRM integration

This app can talk to Meta in both directions:

| Direction | Trigger | What happens |
|---|---|---|
| **Outbound (Lead)** | A customer/lead is created in this app | A `Lead` event is sent to the Meta **Conversions API** with SHA-256 hashed email/phone |
| **Outbound (Purchase)** | An order becomes fully paid | A `Purchase` event with the INR total and `order_id` is sent once per order |
| **Inbound** | Someone submits a Meta **Lead Ad** form | Meta calls `POST /webhooks/meta`, the lead is fetched from the Graph API and saved to `data/customers.xlsx` with source `Meta Lead Ads` and campaign/ad/form attribution |

Credentials are read from `meta_config.py` at the project root. That file is
gitignored — only `meta_config.example.py` is committed.

Current code: `meta_crm.py` (all Meta logic), wired into `app.py` at
`/webhooks/meta`, `/api/meta/status`, and the customer-create endpoint.

---

## 1. Create your config file

```powershell
copy meta_config.example.py meta_config.py
```

Edit `meta_config.py`. You can start with only `PIXEL_ID` filled in: the app
still runs, and `/api/meta/status` shows which pieces are ready.

---

## 2. Collect the credentials

### Pixel / Dataset ID

1. Open **Meta Events Manager** → **Data sources**.
2. Select (or create) the dataset/pixel for this business.
3. Copy the numeric ID at the top of the page into `PIXEL_ID`.

### Conversions API access token (outbound)

1. **Business settings** → **Users** → **System users** → your system user
   (create one if needed, admin role).
2. **Add assets** → assign the dataset/pixel with **Manage** access.
3. **Generate new token** → select your Meta app → enable `ads_management`
   (and `business_management`) → generate.
4. Copy it into `ACCESS_TOKEN`. Treat it like a password.

### App secret and verify token (inbound)

1. **Meta App Dashboard** → your app → **App settings** → **Basic**.
2. Copy **App secret** into `APP_SECRET`.
3. Put any long random string into `VERIFY_TOKEN` (for example, generate one
   with `python -c "import secrets; print(secrets.token_urlsafe(32))"`).

### Page access token (inbound)

Follow Meta's [Lead Ads retrieval guide](https://developers.facebook.com/documentation/ads-commerce/marketing-api/guides/lead-ads/retrieving):
generate a **long-lived Page access token** whose user has `leads_retrieval`,
`pages_show_list`, `pages_read_engagement`, `pages_manage_metadata` and
`ads_management` on the Page. Put it in `PAGE_ACCESS_TOKEN` (if left empty,
`ACCESS_TOKEN` is used).

---

## 3. Configure the webhook in Meta

1. App Dashboard → **Webhooks** → **Page** → **Subscribe to this object**.
2. **Callback URL:** `https://<your-domain>/webhooks/meta`
   (on PythonAnywhere: `https://<username>.pythonanywhere.com/webhooks/meta`).
3. **Verify token:** the exact value of `VERIFY_TOKEN`.
4. Click **Verify and save** — Meta calls `GET /webhooks/meta`, which returns
   `hub.challenge` when the token matches.
5. Subscribe to the **`leadgen`** field.
6. Install the app on the Page / assign the Page to the app so `leadgen`
   notifications are delivered. Make sure your user has leads access in
   **Leads Access Manager**.

The Page `leadgen` webhook subscription covers **all Lead Ads campaigns and
forms on that Page** in the ad account. Each inbound lead stores Meta
attribution fields on the customer record (`meta_lead_id`, `meta_campaign_id`,
`meta_adset_id`, `meta_ad_id`, `meta_form_id`, `meta_page_id`) so leads can be
traced back to the campaign that produced them.

For local development, expose the dev server with a tunnel (e.g.
`ngrok http 5000`) and use the tunnel URL as the callback.

---

## 4. Verify it works

```bash
# Show which credentials are detected (never prints secrets)
python meta_crm.py status

# Ask Meta whether the pasted tokens are valid and what they can see
python meta_crm.py check

# Print the exact JSON that would be sent, without sending it
python meta_crm.py test --dry-run

# Send a real self-test event
python meta_crm.py test
```

To keep tests out of live reporting, set `TEST_EVENT_CODE` from **Events
Manager → Test events**. The event then appears in the Test events tab.

For inbound, use Meta's **Lead Ads Testing Tool** (in the Lead Ads setup page)
to submit a test lead, then check:

- `data/meta.log` for `Lead <id> added as customer`
- the Customers tab for a row whose source is `Meta Lead Ads`
- `GET /api/meta/status` for `"inbound_ready": true`

After editing `meta_config.py` on PythonAnywhere, **reload the web app**.

---

## 5. What gets sent outbound

Adding a customer named `Asha Rao` with an email and phone sends roughly:

```json
{
  "data": [
    {
      "event_name": "Lead",
      "event_time": 1763123456,
      "action_source": "system_generated",
      "event_id": "customer:Asha Rao",
      "custom_data": {
        "event_source": "crm",
        "lead_event_source": "Website CRM"
      },
      "user_data": {
        "em": ["<sha256 of asha@example.com>"],
        "ph": ["<sha256 of 919876543210>"],
        "external_id": ["<sha256 of asha rao>"]
      }
    }
  ]
}
```

- Raw email/phone are **never** sent; they are normalised and SHA-256 hashed
  locally, matching Meta's documented vectors.
- 10-digit Indian numbers automatically get `91` prepended before hashing
  (`DEFAULT_COUNTRY_CODE`).
- `external_id` is a stable hash of the display name, so repeat events stay
  deduplicated.
- Sending happens on a background thread, so creating a customer stays fast.
  Set `SEND_ASYNC = False` to send inline instead.

### If you need the `lead_id` field

`lead_id` is meant to be a Meta Lead Ads lead id (an integer), which this app
only has for inbound leads. `meta_crm.build_lead_event(lead_id=...)` supports
it, and `meta_crm.numeric_lead_id(key)` derives a stable integer when needed.

---

## Troubleshooting

| Symptom | Check |
|---|---|
| `outbound_ready: false` | `PIXEL_ID` and `ACCESS_TOKEN` in `meta_config.py`; reload the app |
| `inbound_ready: false` | `APP_SECRET` and a page/access token |
| Webhook verification returns 403 | `VERIFY_TOKEN` mismatch, or `meta_config.py` not on the server |
| Meta says "invalid signature" | `APP_SECRET` is wrong, or a proxy is rewriting the request body |
| Lead fetched but not saved | `data/meta.log`; duplicate display names are skipped by design |
| `HTTP 400` from Conversions API | inspect `data/meta.log`; usually a bad hash or expired token |
| No outbound event arrives | PythonAnywhere may block outbound hosts; check its whitelist/proxy |

Logs live in `data/meta.log` (gitignored). Processed lead ids are tracked in
`data/meta_leads.json` so Meta's webhook retries do not create duplicates.

---

## Security notes

- `meta_config.py` is gitignored; `data/` already is and holds real PII.
- Never paste tokens, raw emails, or phone numbers into issues, PRs, or logs.
- The webhook rejects any request whose `X-Hub-Signature-256` does not match
  the app secret, using a constant-time comparison.
- Rotate the system-user token and app secret if either is exposed.

---

## Purchase events

When an order becomes fully paid, `_report_purchase()` in `app.py` looks up the
customer's email/phone and sends a `Purchase` event:

```json
{
  "event_name": "Purchase",
  "event_time": 1763123456,
  "action_source": "system_generated",
  "event_id": "order:ORD0007",
  "custom_data": {
    "event_source": "crm",
    "lead_event_source": "Website CRM",
    "value": 1234.5,
    "currency": "INR",
    "order_id": "ORD0007"
  },
  "user_data": {
    "em": ["<sha256>"],
    "ph": ["<sha256>"],
    "external_id": ["<sha256>"]
  }
}
```

It fires from all three payment paths (`/status`, `/partial-pay`, and order
edits). The order is recorded in `data/meta_purchases.json` only after Meta
accepts the event, so a failed send is retried on the next status change and a
successful one is never duplicated.

Set `ENABLED = False` in `meta_config.py` to pause both Lead and Purchase
reporting without removing credentials.
