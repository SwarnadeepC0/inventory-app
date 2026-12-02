# inventory-app

Flask inventory & billing app (saree shop): manage inventory, customers, orders, and generate bills. Data is stored in Excel files under `data/` (not included in this repo).

## Run

```bash
pip install -r requirements.txt
python app.py
```

## Meta (Facebook) CRM integration

Sends `Lead` (new customer) and `Purchase` (fully paid order) events to the
Meta Conversions API, and imports Meta Lead Ads submissions as customers.

```bash
copy meta_config.example.py meta_config.py   # then fill in your credentials
python meta_crm.py status                    # what is configured
```

Full setup walkthrough (app, tokens, webhook, testing):
[`docs/meta-crm-setup.md`](docs/meta-crm-setup.md).

**No Meta developer app?** Inbound leads can instead arrive via a Make.com
scenario (Facebook Lead Ads → `POST /webhooks/leads`, shared-secret auth).
Setup: [`docs/make-leads-setup.md`](docs/make-leads-setup.md).

## Tests

```bash
python -m unittest discover -s tests -v
```
