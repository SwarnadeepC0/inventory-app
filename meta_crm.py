"""Meta (Facebook) CRM integration.

Two directions, both standard-library only:

Outbound  When a customer/lead is created in this app, a ``Lead`` event is
          posted to the Meta Conversions API with SHA-256 hashed email/phone,
          matching the payload shape Meta documents for CRM integrations
          (``action_source=system_generated``, ``custom_data.event_source=crm``).

Inbound   Meta Lead Ads posts ``leadgen`` webhooks to ``/webhooks/meta``. The
          lead is fetched from the Graph API, mapped onto the customer columns
          and stored through the app's ``save_customer()`` function.

Credentials live in ``meta_config.py`` at the project root (gitignored). Copy
``meta_config.example.py`` to ``meta_config.py`` and fill in the values.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, 'data')
LEADS_STATE_FILE = os.path.join(DATA_DIR, 'meta_leads.json')
PURCHASES_STATE_FILE = os.path.join(DATA_DIR, 'meta_purchases.json')
LOG_FILE = os.path.join(DATA_DIR, 'meta.log')

DEFAULT_API_VERSION = 'v27.0'
GRAPH_HOST = 'graph.facebook.com'

log = logging.getLogger('meta_crm')


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_DEFAULTS = {
    'pixel_id': '',              # Events Manager > Data sources > dataset/pixel id
    'access_token': '',          # System user token (Conversions API)
    'page_access_token': '',     # Page token for reading leads; falls back to access_token
    'app_secret': '',            # Meta app secret, used to verify webhook signatures
    'verify_token': '',          # Any long random string, entered in the app dashboard
    'api_version': DEFAULT_API_VERSION,
    'test_event_code': '',       # Optional: sends events to Events Manager > Test events
    'enabled': True,             # Master switch
    'send_async': True,          # Send conversion events from a background thread
    'default_country_code': '91',
    'lead_event_source': 'Website CRM',
    'make_webhook_token': '',     # Shared secret for the Make.com lead bridge (no Meta app needed)
}


def _setup_logging():
    """Log to stderr and to data/meta.log (gitignored, alongside the data)."""
    if log.handlers:
        return
    log.setLevel(logging.INFO)
    formatter = logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s')

    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    log.addHandler(stream)

    if os.environ.get('META_CRM_FILE_LOG', '1') == '0':
        return
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        file_handler = logging.FileHandler(LOG_FILE, encoding='utf-8')
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)
    except OSError:
        pass


def load_config():
    """Read meta_config.py from the project root, falling back to safe defaults.

    A missing config file is not an error: the app runs normally and the
    integration simply reports itself as not configured.
    """
    cfg = dict(_DEFAULTS)
    path = os.path.join(BASE_DIR, 'meta_config.py')
    if not os.path.exists(path):
        return cfg

    import importlib.util

    spec = importlib.util.spec_from_file_location('meta_config', path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # pragma: no cover - misconfigured file
        log.error('Could not import meta_config.py: %s', exc)
        return cfg

    for key in cfg:
        value = getattr(module, key.upper(), None)
        if value is None or value == '':
            continue
        cfg[key] = value
    return cfg


_setup_logging()
CONFIG = load_config()


# ---------------------------------------------------------------------------
# Normalisation and hashing (per Meta's customer information requirements)
# ---------------------------------------------------------------------------

def normalize_email(email):
    """Trim surrounding whitespace and lowercase. Meta hashes this form."""
    return str(email or '').strip().lower()


def normalize_phone(phone, default_country_code=None):
    """Strip everything but digits and add a country code when it is missing."""
    digits = ''.join(ch for ch in str(phone or '') if ch.isdigit())
    if not digits:
        return ''
    if digits.startswith('00'):
        digits = digits[2:]

    country_code = str(
        default_country_code if default_country_code is not None
        else CONFIG.get('default_country_code', '')
    ).lstrip('+')

    if country_code:
        if len(digits) == 10:
            digits = country_code + digits
        elif len(digits) == 11 and digits.startswith('0'):
            digits = country_code + digits[1:]
    return digits


def normalize_name(name):
    """Lowercase, trimmed, single-spaced name (Meta's normalisation)."""
    return ' '.join(str(name or '').strip().lower().split())


def sha256_hex(value):
    """SHA-256 of a UTF-8 string, as required by the Conversions API."""
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def stable_external_id(key):
    """Stable, hashed ``external_id`` for a locally created lead/customer."""
    text = str(key or '').strip()
    return sha256_hex(text.lower()) if text else ''


def numeric_lead_id(key):
    """Stable integer id derived from any lead key.

    Meta's ``lead_id`` field must be an integer. Locally created customers have
    no Meta lead id, so callers who need one can derive a deterministic int.
    """
    text = str(key or '').strip()
    if not text:
        return None
    # 13 hex chars = 52 bits, safe for JavaScript/JSON consumers too.
    return int(hashlib.sha256(text.encode('utf-8')).hexdigest()[:13], 16)


# ---------------------------------------------------------------------------
# Conversions API (outbound)
# ---------------------------------------------------------------------------

def build_lead_event(email='', phone='', lead_id=None, external_id=None,
                     event_id=None, event_time=None, event_name='Lead',
                     lead_event_source=None, first_name='', last_name='',
                     city='', state='', country='', zip_code='',
                     extra_user_data=None, extra_custom_data=None):
    """Build a single CRM-style ``Lead`` event for the Conversions API."""
    user_data = {}

    em = normalize_email(email)
    if em:
        user_data['em'] = [sha256_hex(em)]

    ph = normalize_phone(phone)
    if ph:
        user_data['ph'] = [sha256_hex(ph)]

    fn = normalize_name(first_name)
    if fn:
        user_data['fn'] = [sha256_hex(fn)]

    ln = normalize_name(last_name)
    if ln:
        user_data['ln'] = [sha256_hex(ln)]

    ct = normalize_name(city)
    if ct:
        user_data['ct'] = [sha256_hex(ct.replace(' ', ''))]

    st = normalize_name(state)
    if st:
        user_data['st'] = [sha256_hex(st.replace(' ', ''))]

    co = normalize_name(country)
    if co:
        user_data['country'] = [sha256_hex(co.replace(' ', ''))]

    zp = str(zip_code or '').strip().lower().replace(' ', '').replace('-', '')
    if zp:
        user_data['zp'] = [sha256_hex(zp)]

    if lead_id is not None:
        user_data['lead_id'] = int(lead_id)

    ext = stable_external_id(external_id) if external_id else ''
    if ext:
        user_data['external_id'] = [ext]

    if extra_user_data:
        user_data.update(extra_user_data)

    custom_data = {
        'event_source': 'crm',
        'lead_event_source': lead_event_source or CONFIG.get('lead_event_source', 'Website CRM'),
    }
    if extra_custom_data:
        custom_data.update(extra_custom_data)

    event = {
        'event_name': event_name,
        'event_time': int(event_time if event_time is not None else time.time()),
        'action_source': 'system_generated',
        'custom_data': custom_data,
        'user_data': user_data,
    }
    if event_id:
        event['event_id'] = str(event_id)
    return event


def _json_or_text(raw):
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return raw[:500]


def send_events(events, timeout=10):
    """POST events to ``/<version>/<pixel_id>/events``. Returns a result dict."""
    cfg = CONFIG
    if not cfg.get('enabled'):
        return {'ok': False, 'error': 'integration disabled'}

    pixel_id = str(cfg.get('pixel_id') or '').strip()
    access_token = str(cfg.get('access_token') or '').strip()
    if not pixel_id or not access_token:
        log.info('Conversions API send skipped: pixel_id/access_token not configured')
        return {'ok': False, 'error': 'pixel_id and access_token are required'}

    events = [e for e in events or [] if e.get('user_data')]
    if not events:
        return {'ok': False, 'error': 'no event had email, phone or external_id'}

    endpoint = 'https://{host}/{version}/{pixel}/events'.format(
        host=GRAPH_HOST,
        version=cfg.get('api_version') or DEFAULT_API_VERSION,
        pixel=urllib.parse.quote(pixel_id, safe=''),
    )
    url = endpoint + '?' + urllib.parse.urlencode({'access_token': access_token})

    body = {'data': events}
    if cfg.get('test_event_code'):
        body['test_event_code'] = cfg['test_event_code']

    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode('utf-8'),
        method='POST',
        headers={'Content-Type': 'application/json'},
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode('utf-8', 'replace')
            result = _json_or_text(raw)
            log.info('Conversions API accepted %d event(s): %s', len(events), result)
            return {'ok': True, 'status': response.status, 'response': result}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')
        log.error('Conversions API HTTP %s: %s', exc.code, detail[:500])
        return {'ok': False, 'status': exc.code, 'error': _json_or_text(detail)}
    except Exception as exc:  # network problems, DNS, timeouts
        log.error('Conversions API request failed: %s', exc)
        return {'ok': False, 'error': str(exc)}


def send_lead_event(**kwargs):
    """Build and send one Lead event synchronously (used by the CLI)."""
    event = build_lead_event(**kwargs)
    if not event['user_data']:
        return {'ok': False, 'error': 'no email, phone or external_id to send'}
    return send_events([event])


def _dispatch_event(event, on_success=None, thread_name='meta-capi-send'):
    """Send now or on a daemon thread; run bookkeeping only after success."""
    if not event.get('user_data'):
        return {'ok': False, 'error': 'no email, phone or external_id'}

    if not CONFIG.get('enabled'):
        return {'ok': False, 'error': 'integration disabled'}

    def deliver():
        result = send_events([event])
        if result.get('ok') and on_success is not None:
            try:
                on_success()
            except Exception as exc:  # pragma: no cover - disk problems
                log.error('Post-send bookkeeping failed: %s', exc)

    if not CONFIG.get('send_async', True):
        result = send_events([event])
        if result.get('ok') and on_success is not None:
            on_success()
        return result

    threading.Thread(target=deliver, daemon=True, name=thread_name).start()
    return {'ok': True, 'queued': True, 'event_id': event.get('event_id')}


def send_lead_event_async(**kwargs):
    """Queue one Lead event on a daemon thread so requests stay fast."""
    event = build_lead_event(**kwargs)
    if not event['user_data']:
        log.info('Lead event not sent: no email, phone or external_id')
        return {'ok': False, 'error': 'no email, phone or external_id'}
    return _dispatch_event(event)


def build_purchase_event(order_id, value, currency='INR', **kwargs):
    """Build a Purchase event for a completed sale."""
    custom_data = {
        'value': round(float(value), 2),
        'currency': str(currency or 'INR').upper(),
        'order_id': str(order_id),
    }
    custom_data.update(kwargs.pop('extra_custom_data', None) or {})

    event_id = kwargs.pop('event_id', 'order:{0}'.format(order_id))
    return build_lead_event(
        event_name='Purchase',
        event_id=event_id,
        extra_custom_data=custom_data,
        **kwargs
    )


def send_purchase_event_async(order_id, value, currency='INR', **kwargs):
    """Queue a Purchase event.

    The order is only recorded as reported once Meta accepts the event, so a
    later status update retries if delivery failed.
    """
    event = build_purchase_event(order_id, value, currency, **kwargs)
    if not event['user_data']:
        log.info('Purchase event not sent: no email, phone or external_id')
        return {'ok': False, 'error': 'no email, phone or external_id'}
    return _dispatch_event(
        event,
        on_success=lambda: mark_purchase_sent(order_id),
        thread_name='meta-capi-purchase',
    )


# ---------------------------------------------------------------------------
# Webhooks (inbound)
# ---------------------------------------------------------------------------

def verify_token_ok(token):
    """Constant-time check of the hub.verify_token query parameter."""
    expected = str(CONFIG.get('verify_token') or '')
    if not expected:
        log.error('Meta webhook verification failed: verify_token is not configured')
        return False
    return hmac.compare_digest(str(token or ''), expected)


def verify_signature(raw_body, signature_header):
    """Validate the X-Hub-Signature-256 header against the app secret."""
    secret = str(CONFIG.get('app_secret') or '')
    if not secret:
        log.error('Meta webhook rejected: app_secret is not configured')
        return False
    if not signature_header or not signature_header.startswith('sha256='):
        return False
    if isinstance(raw_body, str):
        raw_body = raw_body.encode('utf-8')
    expected = 'sha256=' + hmac.new(secret.encode('utf-8'), raw_body,
                                    hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def fetch_lead(leadgen_id, timeout=10):
    """Fetch one lead from the Graph API. Returns ``{'ok':..., 'lead':...}``."""
    token = str(CONFIG.get('page_access_token') or CONFIG.get('access_token') or '').strip()
    if not token:
        return {'ok': False, 'error': 'no page_access_token/access_token configured'}

    url = 'https://{host}/{version}/{lead}?{query}'.format(
        host=GRAPH_HOST,
        version=CONFIG.get('api_version') or DEFAULT_API_VERSION,
        lead=urllib.parse.quote(str(leadgen_id), safe=''),
        query=urllib.parse.urlencode({
            'fields': 'created_time,field_data,form_id,ad_id,adset_id,campaign_id',
            'access_token': token,
        }),
    )
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return {'ok': True, 'lead': json.loads(response.read().decode('utf-8'))}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')
        log.error('Lead %s fetch failed: HTTP %s %s', leadgen_id, exc.code, detail[:300])
        return {'ok': False, 'status': exc.code, 'error': _json_or_text(detail)}
    except Exception as exc:
        log.error('Lead %s fetch failed: %s', leadgen_id, exc)
        return {'ok': False, 'error': str(exc)}


def lead_fields(lead):
    """Turn ``field_data`` into a flat ``{name: first_value}`` dict."""
    fields = {}
    for item in (lead or {}).get('field_data') or []:
        name = str(item.get('name') or '').strip().lower()
        values = item.get('values') or []
        if name and values:
            fields[name] = values[0]
    return fields


_ALIASES = {
    'first_name': ('first_name', 'firstname', 'given_name'),
    'last_name': ('last_name', 'lastname', 'surname', 'family_name'),
    'full_name': ('full_name', 'fullname', 'name'),
    'email': ('email', 'email_address', 'e-mail'),
    'phone': ('phone_number', 'phone', 'mobile', 'mobile_number', 'contact_number'),
    'city': ('city', 'town'),
    'state': ('state', 'province', 'region'),
    'country': ('country',),
    'address': ('address', 'street_address', 'address_line1', 'full_address'),
    'company': ('company_name', 'company', 'business_name'),
    'gender': ('gender', 'sex'),
}


def lead_to_customer(lead, source='Meta Lead Ads'):
    """Map Graph API lead data onto this app's customer columns."""
    fields = lead_fields(lead)

    def pick(keys):
        for key in keys:
            value = fields.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ''

    first = pick(_ALIASES['first_name'])
    last = pick(_ALIASES['last_name'])
    full = pick(_ALIASES['full_name']) or ' '.join(p for p in (first, last) if p)
    email = pick(_ALIASES['email'])
    phone = pick(_ALIASES['phone'])
    if not full:
        full = email or phone or 'Meta lead {0}'.format((lead or {}).get('id', ''))

    return {
        'display_name': full,
        'customer_type': 'Individual',
        'gender': pick(_ALIASES['gender']),
        'first_name': first,
        'last_name': last,
        'company_name': pick(_ALIASES['company']),
        'email': email,
        'phone1': phone,
        'phone2': '',
        'gst_treatment': '',
        'place_of_supply': pick(_ALIASES['state']),
        'tax_preference': '',
        'address_line': pick(_ALIASES['address']),
        'city': pick(_ALIASES['city']),
        'state': pick(_ALIASES['state']),
        'country': pick(_ALIASES['country']),
        'source': source,
        'meta_lead_id': str((lead or {}).get('id') or ''),
        'meta_campaign_id': str((lead or {}).get('campaign_id') or ''),
        'meta_adset_id': str((lead or {}).get('adset_id') or ''),
        'meta_ad_id': str((lead or {}).get('ad_id') or ''),
        'meta_form_id': str((lead or {}).get('form_id') or ''),
    }


# ---------------------------------------------------------------------------
# Idempotency: Meta retries webhooks, so remember processed leadgen ids
# ---------------------------------------------------------------------------

_state_lock = threading.Lock()


def _load_json(path):
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_json(path, data):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, indent=1, sort_keys=True)
    os.replace(tmp, path)


def _load_state():
    return _load_json(LEADS_STATE_FILE)


def already_seen(leadgen_id):
    return str(leadgen_id) in _load_state()


def mark_seen(leadgen_id, info=None):
    with _state_lock:
        state = _load_state()
        state[str(leadgen_id)] = {
            'processed_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'info': info or {},
        }
        _save_json(LEADS_STATE_FILE, state)


def purchase_already_sent(order_id):
    """True if a Purchase event was already delivered for this order."""
    return str(order_id) in _load_json(PURCHASES_STATE_FILE)


def mark_purchase_sent(order_id):
    with _state_lock:
        state = _load_json(PURCHASES_STATE_FILE)
        state[str(order_id)] = {
            'sent_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        }
        _save_json(PURCHASES_STATE_FILE, state)


# ---------------------------------------------------------------------------
# Webhook handler used by app.py
# ---------------------------------------------------------------------------

def handle_webhook(raw_body, signature_header, save_customer=None):
    """Verify and process a Meta webhook payload.

    Returns ``(status_code, payload)``. ``save_customer`` is the app's Excel
    writer, passed in to avoid a circular import.
    """
    if isinstance(raw_body, str):
        raw_body = raw_body.encode('utf-8')

    if not verify_signature(raw_body, signature_header):
        return 403, {'status': 'forbidden', 'error': 'invalid signature'}

    try:
        payload = json.loads(raw_body.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return 400, {'status': 'bad_request', 'error': 'invalid json'}

    if payload.get('object') != 'page':
        # Other webhook objects (Instagram, WhatsApp, ...) are ignored.
        return 200, {'status': 'ignored'}

    processed = 0
    skipped = 0
    failed = 0

    for entry in payload.get('entry') or []:
        for change in entry.get('changes') or []:
            if change.get('field') != 'leadgen':
                continue

            value = change.get('value') or {}
            leadgen_id = value.get('leadgen_id')
            if not leadgen_id:
                continue

            if already_seen(leadgen_id):
                log.info('Lead %s already processed, skipping', leadgen_id)
                skipped += 1
                continue

            result = fetch_lead(leadgen_id)
            if not result.get('ok'):
                log.error('Lead %s could not be fetched; Meta may retry', leadgen_id)
                failed += 1
                continue

            lead = result['lead']
            customer = lead_to_customer(lead)
            customer['meta_page_id'] = str(value.get('page_id') or '')

            attribution = {
                'form_id': value.get('form_id') or lead.get('form_id'),
                'page_id': value.get('page_id'),
                'campaign_id': lead.get('campaign_id'),
                'adset_id': lead.get('adset_id'),
                'ad_id': lead.get('ad_id'),
            }

            if save_customer is not None:
                try:
                    ok, message = save_customer(customer)
                except Exception as exc:
                    log.error('Lead %s customer save failed: %s', leadgen_id, exc)
                    failed += 1
                    continue
                if not ok:
                    log.info('Lead %s not added: %s', leadgen_id, message)
                    skipped += 1
                    mark_seen(leadgen_id, {**attribution, 'reason': str(message)})
                    continue
                log.info('Lead %s added as customer', leadgen_id)
            mark_seen(leadgen_id, attribution)
            processed += 1

    status = 500 if failed else 200
    return status, {
        'status': 'ok' if not failed else 'partial',
        'processed': processed,
        'skipped': skipped,
        'failed': failed,
    }


# ---------------------------------------------------------------------------
# Make.com lead bridge (inbound without a Meta developer app)
# ---------------------------------------------------------------------------

def make_token_ok(token):
    """Constant-time check of the shared secret sent by Make.com."""
    expected = str(CONFIG.get('make_webhook_token') or '')
    if not expected:
        log.error('Make webhook rejected: make_webhook_token is not configured')
        return False
    return hmac.compare_digest(str(token or ''), expected)


def handle_make_lead(payload, save_customer=None):
    """Process one lead forwarded by a Make.com scenario.

    Accepts either Meta's native shape (``field_data`` list) or a flat dict of
    fields (``full_name``, ``email``, ``phone_number``, ...). Returns
    ``(status_code, payload)``. Duplicate lead ids are skipped.
    """
    if not isinstance(payload, dict) or not payload:
        return 400, {'status': 'bad_request', 'error': 'expected a JSON object'}

    leadgen_id = payload.get('leadgen_id') or payload.get('id')
    if not leadgen_id:
        return 400, {'status': 'bad_request', 'error': 'missing lead id (leadgen_id or id)'}

    if already_seen(leadgen_id):
        log.info('Lead %s already processed, skipping', leadgen_id)
        return 200, {'status': 'ok', 'processed': 0, 'skipped': 1}

    # Normalise to Meta's lead shape so lead_to_customer() can map the fields.
    lead = {
        'id': leadgen_id,
        'form_id': payload.get('form_id', ''),
        'campaign_id': payload.get('campaign_id', ''),
        'adset_id': payload.get('adset_id', ''),
        'ad_id': payload.get('ad_id', ''),
    }
    if isinstance(payload.get('field_data'), list):
        lead['field_data'] = payload['field_data']
    else:
        # Flat payload: turn every scalar key/value into Meta-style field_data.
        skip = {'leadgen_id', 'id', 'form_id', 'campaign_id', 'adset_id',
                'ad_id', 'page_id', 'created_time', 'token'}
        lead['field_data'] = [
            {'name': key, 'values': [str(value)]}
            for key, value in payload.items()
            if key not in skip and isinstance(value, (str, int, float))
        ]

    customer = lead_to_customer(lead)
    customer['meta_page_id'] = str(payload.get('page_id') or '')

    if save_customer is not None:
        try:
            ok, message = save_customer(customer)
        except Exception as exc:
            log.error('Lead %s customer save failed: %s', leadgen_id, exc)
            return 500, {'status': 'error', 'error': 'customer save failed'}
        if not ok:
            log.info('Lead %s not added: %s', leadgen_id, message)
            mark_seen(leadgen_id, {'reason': str(message)})
            return 200, {'status': 'ok', 'processed': 0, 'skipped': 1,
                         'reason': str(message)}

    mark_seen(leadgen_id, {
        'form_id': lead['form_id'],
        'campaign_id': lead['campaign_id'],
        'adset_id': lead['adset_id'],
        'ad_id': lead['ad_id'],
        'via': 'make.com',
    })
    log.info('Lead %s added as customer via Make.com', leadgen_id)
    return 200, {'status': 'ok', 'processed': 1, 'skipped': 0,
                 'customer': customer['display_name']}


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------

def _graph_get(path, token, timeout=10, **params):
    """Small Graph API GET helper used by the credential checker."""
    query = dict(params)
    query['access_token'] = token
    url = 'https://{host}/{version}/{path}?{query}'.format(
        host=GRAPH_HOST,
        version=CONFIG.get('api_version') or DEFAULT_API_VERSION,
        path=str(path).lstrip('/'),
        query=urllib.parse.urlencode(query),
    )
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return {'ok': True, 'data': json.loads(response.read().decode('utf-8'))}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')
        return {'ok': False, 'status': exc.code, 'error': _json_or_text(detail)}
    except Exception as exc:
        return {'ok': False, 'error': str(exc)}


def check_credentials():
    """Call the Graph API to prove the configured tokens actually work."""
    cfg = CONFIG
    checks = {}

    token = str(cfg.get('access_token') or '')
    if token:
        checks['access_token'] = _graph_get('me', token, fields='id,name')

    page_token = str(cfg.get('page_access_token') or '')
    if page_token:
        checks['page_access_token'] = _graph_get('me', page_token, fields='id,name')

    pixel_id = str(cfg.get('pixel_id') or '')
    if pixel_id and (token or page_token):
        checks['pixel'] = _graph_get(pixel_id, token or page_token, fields='id,name')

    return {'status': status(), 'checks': checks}


def status():
    """Non-secret configuration summary, safe to expose over HTTP."""
    cfg = CONFIG
    has_token = bool(cfg.get('access_token'))
    has_page_token = bool(cfg.get('page_access_token') or cfg.get('access_token'))
    return {
        'enabled': bool(cfg.get('enabled')),
        'api_version': cfg.get('api_version'),
        'outbound_ready': bool(cfg.get('enabled') and cfg.get('pixel_id') and has_token),
        'inbound_ready': bool(cfg.get('app_secret') and has_page_token),
        'configured': {
            'pixel_id': bool(cfg.get('pixel_id')),
            'access_token': has_token,
            'page_access_token': bool(cfg.get('page_access_token')),
            'app_secret': bool(cfg.get('app_secret')),
            'verify_token': bool(cfg.get('verify_token')),
            'test_event_code': bool(cfg.get('test_event_code')),
            'make_webhook_token': bool(cfg.get('make_webhook_token')),
        },
        'lead_event_source': cfg.get('lead_event_source'),
        'processed_leads': len(_load_state()),
        'purchases_reported': len(_load_json(PURCHASES_STATE_FILE)),
    }


# ---------------------------------------------------------------------------
# CLI: python meta_crm.py status | test [--dry-run]
# ---------------------------------------------------------------------------

def _main(argv):
    action = argv[1] if len(argv) > 1 else 'status'

    if action == 'status':
        print(json.dumps(status(), indent=2))
        return 0

    if action == 'check':
        print(json.dumps(check_credentials(), indent=2, default=str))
        return 0

    if action == 'test':
        event = build_lead_event(
            email='test@example.com',
            phone='9876543210',
            external_id='meta-crm-selftest',
            event_id='meta-crm-selftest',
            lead_event_source='Integration self-test',
        )
        if '--dry-run' in argv:
            print(json.dumps({'data': [event]}, indent=2))
            return 0
        CONFIG['send_async'] = False
        result = send_events([event])
        print(json.dumps(result, indent=2, default=str))
        return 0 if result.get('ok') else 1

    print('usage: python meta_crm.py [status|check|test [--dry-run]]')
    return 2


if __name__ == '__main__':
    import sys

    raise SystemExit(_main(sys.argv))
