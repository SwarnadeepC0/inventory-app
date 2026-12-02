"""Meta (Facebook) CRM credentials — TEMPLATE.

Copy this file to ``meta_config.py`` in the same folder and fill in the values.
``meta_config.py`` is gitignored, so these secrets never reach GitHub.

    copy meta_config.example.py meta_config.py     # Windows
    cp meta_config.example.py meta_config.py       # macOS/Linux

Never commit the filled-in file. On PythonAnywhere, create it in the web app's
directory (/home/<user>/inventory-app) and reload the web app after changes.
"""

# Events Manager > Data sources > your dataset (pixel). This is the only value
# needed to receive leads. Required to send events.
PIXEL_ID = ""

# System user access token with ads_management, used to send Conversions API
# events. Business settings > Users > System users > Generate token.
ACCESS_TOKEN = ""

# Page access token used to read lead details (leads_retrieval). Falls back to
# ACCESS_TOKEN when empty.
PAGE_ACCESS_TOKEN = ""

# Meta app secret: App dashboard > App settings > Basic > App secret.
# Required to verify the X-Hub-Signature-256 header on incoming webhooks.
APP_SECRET = ""

# Any long random string. Enter the SAME value under
# Webhooks > Verify token when configuring the callback URL in the app.
VERIFY_TOKEN = ""

# Shared secret for the Make.com lead bridge (POST /webhooks/leads).
# Alternative inbound path that needs NO Meta developer app: a Make.com
# scenario watches Facebook Lead Ads and forwards each lead with this token
# in the X-Webhook-Token header. Generate with:
#   python -c "import secrets; print(secrets.token_urlsafe(32))"
MAKE_WEBHOOK_TOKEN = ""

# Graph API version. v27.0 was current in November 2026.
API_VERSION = "v27.0"

# Optional: paste a code from Events Manager > Test events to keep test events
# out of your live reporting. Leave empty in production.
TEST_EVENT_CODE = ""

# Master switch. Set False to pause the integration without removing credentials.
ENABLED = True

# Send outbound events from a background thread so saving a customer stays fast.
SEND_ASYNC = True

# Country code added to 10-digit phone numbers before hashing (India = 91).
DEFAULT_COUNTRY_CODE = "91"

# Label Meta receives as custom_data.lead_event_source.
LEAD_EVENT_SOURCE = "Website CRM"
