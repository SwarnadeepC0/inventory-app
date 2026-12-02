# Inbound leads via Make.com (no Meta developer app needed)

Alternative to the native Meta webhook (`/webhooks/meta`) for accounts that
cannot register a Meta developer app. A Make.com scenario watches your
Facebook Lead Ads form and forwards each lead to this app, which saves it as
a customer with campaign attribution.

```
Lead Ad submitted → Make.com "Watch Leads" → POST /webhooks/leads → customer created
```

## 1. Server config

In `meta_config.py` on the server (gitignored), set:

```python
MAKE_WEBHOOK_TOKEN = "<long random string>"   # generate with secrets.token_urlsafe(32)
```

Reload the web app after editing. `GET /api/meta/status` then shows
`"make_webhook_token": true` under `configured`.

## 2. Make.com scenario

1. Create a free account at [make.com](https://www.make.com) and open a new scenario.
2. Add the first module: **Facebook Lead Ads → Watch Leads**. Connect your
   Facebook account, then pick your **Page** and **lead form** (e.g. the
   Instant Form used by your campaigns). Set the schedule (e.g. every 1 min).
3. Add a second module: **HTTP → Make a request**:
   - **URL:** `https://<your-domain>/webhooks/leads`
   - **Method:** `POST`
   - **Headers:** `X-Webhook-Token` = the `MAKE_WEBHOOK_TOKEN` value
   - **Body type:** `Raw` → **Content type:** `JSON (application/json)`
   - **Request content:** map the lead, e.g.

     ```json
     {
       "leadgen_id": "{{lead id from module 1}}",
       "form_id": "{{form id}}",
       "campaign_id": "{{campaign id}}",
       "adset_id": "{{adset id}}",
       "ad_id": "{{ad id}}",
       "page_id": "{{page id}}",
       "full_name": "{{full_name field}}",
       "email": "{{email field}}",
       "phone_number": "{{phone_number field}}"
     }
     ```

     Flat keys are fine — the app maps common aliases (`full_name`, `name`,
     `email`, `phone_number`, `mobile`, `city`, ...). Meta's native
     `field_data` array shape is also accepted if you forward it instead.
4. Save and **Run once**, then submit a test lead (Meta Lead Ads testing tool
   or the form preview). Check:
   - HTTP module returns `200 {"status": "ok", "processed": 1}`
   - Customers tab shows the lead with source `Meta Lead Ads`
   - `data/meta_leads.json` on the server records the processed lead id
5. Turn the scenario **ON**.

## Notes

- **Idempotency:** lead ids are tracked in `data/meta_leads.json`, so retries
  and duplicate deliveries never create duplicate customers.
- **Security:** only requests with the exact `X-Webhook-Token` are accepted
  (constant-time comparison). Keep the token out of git and screenshots.
- **Attribution:** when Make provides campaign/adset/ad/form ids they are
  stored on the customer (`meta_campaign_id`, `meta_adset_id`, ...), same as
  the native webhook path.
- The outbound Conversions API flow is unaffected and keeps working.
