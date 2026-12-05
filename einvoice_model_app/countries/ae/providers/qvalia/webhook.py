"""Qvalia partner webhook: the listener Qvalia calls, plus the "Configure
Webhook" button on Qvalia Partner Settings.

Qvalia's webhook is PARTNER-LEVEL: one subscription, with
``includeChildAccounts`` so every client company is covered at once. It is a
full-set replace — each configure call resends the complete list of event
types to the single listener URL.

Delivery is signed:
    X-Qvalia-Signature: t=<unix>,v1=<hex>
    v1 = HMAC-SHA256( "<t>.<raw body>", webhook_secret )
with a 5-minute tolerance. Events are deduped on X-Qvalia-Event-Id and are
NOT retried, so the listener must accept quickly and do its work idempotently.
"""

import hashlib
import hmac
import json
import time

import frappe
from frappe import _
from frappe.utils import now_datetime

from einvoice_model_app.countries.ae.providers.qvalia.client import QvaliaPartnerClient

# The events we subscribe to. Outgoing lifecycle + FTA registration signals.
DEFAULT_EVENT_TYPES = (
    "new_document",
    "document_delivery",
    "document_delayed",
    "document_error",
    "ae_fta_registered",
    "ae_fta_updated",
    "ae_fta_deregistered",
)

# Event type -> reporting status to stamp on the matching invoice. None means
# "leave as pending" (the document is still in flight).
EVENT_REPORTING_STATUS = {
    "document_delivery": "reported",   # delivered and final
    "document_error": "failed",
    "document_delayed": None,
}

SIGNATURE_TOLERANCE_SEC = 5 * 60
INVOICE_DOCTYPES = ("Sales Invoice", "Purchase Invoice")
WEBHOOK_LOG = "E-Invoice Webhook Log"


# ---------------------------------------------------------------- listener URL
def _child_account_reg_nos():
    """The complete set of Qvalia child accountRegNos to subscribe: every
    enabled E-Invoice Settings row's Client ID (= accountRegNo). This is the
    list Qvalia's includeChildAccounts expects; re-run Configure Webhook after
    onboarding a new company to add it."""
    rows = frappe.get_all(
        "E-Invoice Settings",
        filters={"enabled": 1, "provider": "Qvalia", "client_id": ["is", "set"]},
        pluck="client_id",
    )
    # dedupe, drop blanks, keep order stable
    seen, out = set(), []
    for acct in rows:
        acct = (acct or "").strip()
        if acct and acct not in seen:
            seen.add(acct)
            out.append(acct)
    return out


def listener_url():
    """The public URL Qvalia should POST events to. Must be reachable from the
    internet (the live site's domain), not a localhost bench."""
    base = frappe.utils.get_url().rstrip("/")
    return f"{base}/api/method/einvoice_model_app.countries.ae.providers.qvalia.webhook.receive"


def _candidate_secrets():
    """Every signing secret an incoming delivery could be signed with: each
    enabled company's own per-account webhook secret, plus the partner secret.
    A delivery is accepted when it verifies against any of them, so partner-level
    and per-company webhooks both work on the same listener."""
    secrets = []
    try:
        for name in frappe.get_all(
            "E-Invoice Settings",
            filters={"enabled": 1, "provider": "Qvalia"},
            pluck="name",
        ):
            s = frappe.get_doc("E-Invoice Settings", name).get_password("webhook_secret", raise_exception=False)
            if s:
                secrets.append(s)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Qvalia Webhook Secret Lookup")
    try:
        partner = QvaliaPartnerClient().webhook_secret()
        if partner:
            secrets.append(partner)
    except Exception:
        pass
    # Some providers sign with the secret shown minus a display prefix
    # (e.g. "whsec_"). Accept both the stored value and the prefix-stripped
    # form, so either convention verifies.
    expanded = []
    for s in secrets:
        expanded.append(s)
        if s.startswith("whsec_"):
            expanded.append(s[len("whsec_"):])
    # dedupe, keep order
    seen, out = set(), []
    for s in expanded:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


# ---------------------------------------------------------------- signature
def _verify_signature(raw_body, header, secret):
    """True when ``header`` ("t=..,v1=..") is a valid, in-tolerance signature
    of ``raw_body`` for ``secret``. Empty secret or header -> False."""
    if not secret or not header:
        return False
    parts = {}
    for piece in header.split(","):
        k, _sep, v = piece.strip().partition("=")
        parts[k.strip()] = v.strip()
    t, v1 = parts.get("t"), parts.get("v1")
    if not t or not v1:
        return False
    try:
        if abs(time.time() - int(t)) > SIGNATURE_TOLERANCE_SEC:
            return False
    except (TypeError, ValueError):
        return False
    if isinstance(raw_body, bytes):
        raw_body = raw_body.decode("utf-8", "replace")
    signed = f"{t}.{raw_body}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, v1)


# ---------------------------------------------------------------- dispatch
def _get(event, *keys):
    """First present, non-empty value among ``keys`` in the event dict."""
    for k in keys:
        v = event.get(k)
        if v:
            return v
    meta = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
    for k in keys:
        v = meta.get(k)
        if v:
            return v
    return None


def _find_invoice(integration_id):
    """(doctype, name) of the invoice whose Document ID is this integration id,
    or (None, None)."""
    if not integration_id:
        return None, None
    for doctype in INVOICE_DOCTYPES:
        name = frappe.db.get_value(doctype, {"custom_document_id": integration_id}, "name")
        if name:
            return doctype, name
    return None, None


def _apply_event(event_type, event):
    """Update the matching invoice for a document lifecycle event. Returns a
    dict of what was touched, for the log."""
    integration_id = _get(event, "integrationId", "globalTransactionId", "documentId")

    # Received document: capture it into E-Invoice Incoming Invoice (fetch its
    # content from Qvalia). This is a document arriving for us, not a status
    # update on something we sent, so handle it before the outgoing matching.
    direction = (_get(event, "direction") or "").strip().lower()
    if direction == "incoming":
        incoming_name = None
        try:
            from einvoice_model_app.core.incoming import capture_incoming_event

            incoming_name = capture_incoming_event(event)
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Qvalia Webhook Incoming Capture")
        return {
            "document_id": integration_id,
            "invoice_number": incoming_name,
            "reporting_status": None,
            "incoming": True,
        }

    doctype, name = _find_invoice(integration_id)
    reporting_status = EVENT_REPORTING_STATUS.get(event_type)

    result = {
        "document_id": integration_id,
        "invoice_number": name,
        "reporting_status": reporting_status,
    }
    if not name:
        return result  # new_document / FTA events with no local invoice yet

    doc = frappe.get_doc(doctype, name)
    doc.db_set("custom_document_status_response", json.dumps(event, default=str), update_modified=False)
    if reporting_status and reporting_status != (doc.get("custom_reporting_status") or "").lower():
        doc.db_set("custom_reporting_status", reporting_status)

    # On confirmed delivery, pull the signed XML / PDF if we don't have it yet.
    if event_type == "document_delivery":
        try:
            from einvoice_model_app.core.status_sync import attach_missing_documents

            attach_missing_documents(doctype, name)
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Qvalia Webhook Attach Error")

    frappe.db.commit()  # nosemgrep: frappe-manual-commit
    return result


def _s(value, limit=140):
    """Coerce any value to a short string for a Data field (an event may put a
    dict/number where we expect text, which would otherwise break the insert)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        value = json.dumps(value, default=str)
    return value[:limit]


def _human_status(event):
    """A concise, readable status for the log's Data column: the error reason
    on a document_error, otherwise the nested status value."""
    status_obj = event.get("status") if isinstance(event.get("status"), dict) else {}
    return event.get("error") or status_obj.get("status") or _get(event, "status")


def _log(event_type, event, applied, event_id):
    body = json.dumps({"event_id": event_id, "event": event}, default=str, indent=2)
    try:
        frappe.get_doc(
            {
                "doctype": WEBHOOK_LOG,
                "event_type": _s(event_type),
                "document_id": _s(applied.get("document_id")),
                "participant_id": _s(_get(event, "participantId", "peppolId", "tin")),
                "status": _s(_human_status(event)),
                "reporting_status": _s(applied.get("reporting_status")),
                "invoice_number": _s(applied.get("invoice_number")),
                "webhook_response": body,
            }
        ).insert(ignore_permissions=True)
        frappe.db.commit()  # nosemgrep: frappe-manual-commit
    except Exception:
        # Never lose the event: keep the full body in the Error Log if the row insert fails.
        frappe.log_error(f"{frappe.get_traceback()}\n\nEVENT:\n{body}", "Qvalia Webhook Log Error")


# ---------------------------------------------------------------- the listener
@frappe.whitelist(allow_guest=True)
def receive(*args, **kwargs):
    """Public endpoint Qvalia POSTs each webhook event to. Verifies the HMAC
    signature, dedupes on the event id, then applies the event to the matching
    invoice. Always answers 200 once accepted (Qvalia does not retry)."""
    raw = frappe.request.get_data() if frappe.request else b""
    headers = frappe.request.headers if frappe.request else {}
    signature = headers.get("X-Qvalia-Signature")
    event_id = headers.get("X-Qvalia-Event-Id")

    candidates = _candidate_secrets()
    if not any(_verify_signature(raw, signature, s) for s in candidates):
        # Diagnostic (no secret values): the signature header is t + an HMAC
        # hash, not the secret, so it is safe to record while we validate the
        # webhook. Lets us tell a missing header / clock skew from a real
        # key mismatch. Remove once per-company webhooks are proven.
        frappe.log_error(
            f"signature rejected\nheader={signature!r}\ncandidates={len(candidates)}\n"
            f"body_len={len(raw)}\nevent_id={event_id!r}",
            "Qvalia Webhook Signature Rejected",
        )
        frappe.local.response["http_status_code"] = 401
        return {"status": "error", "message": "invalid signature"}

    # Dedupe: Qvalia sends each event once, but a network hiccup could repeat
    # it. Skip an event id we've already processed (24h window).
    if event_id:
        dedupe_key = f"qvalia_webhook_event:{event_id}"
        if frappe.cache().get_value(dedupe_key):
            return {"status": "ok", "deduped": True}
        frappe.cache().set_value(dedupe_key, "1", expires_in_sec=24 * 60 * 60)

    try:
        event = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError):
        frappe.local.response["http_status_code"] = 400
        return {"status": "error", "message": "invalid JSON body"}
    if not isinstance(event, dict):
        event = {"payload": event}

    event_type = (_get(event, "type", "event", "eventType") or "unknown").strip()

    try:
        applied = _apply_event(event_type, event)
    except Exception:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), f"Qvalia Webhook Apply Error - {event_type}")
        applied = {"document_id": _get(event, "integrationId"), "invoice_number": None, "reporting_status": None}

    _log(event_type, event, applied, event_id)
    return {"status": "ok", "event_type": event_type, "matched_invoice": applied.get("invoice_number")}


# ---------------------------------------------------------------- configure button
@frappe.whitelist()
def configure_webhook():
    """"Configure Webhook" on Qvalia Partner Settings: register (or replace)
    the single partner webhook pointing at this site's listener, for every
    child account. Needs write on the partner single (System Manager).

    Qvalia GENERATES the signing secret and returns it (``data.signingSecret``)
    only on the PUT that first creates the subscription — we capture it into
    the Webhook Secret field right away, since it can't be shown again (a later
    update PUT returns no secret and the stored one is kept)."""
    doc = frappe.get_single("Qvalia Partner Settings")
    doc.check_permission("write")

    children = _child_account_reg_nos()
    if not children:
        frappe.throw(
            _(
                "No enabled Qvalia companies to subscribe. Enable at least one E-Invoice "
                "Settings row (Provider = Qvalia, with its account reg. no in Client ID) first."
            )
        )

    url = listener_url()
    client = QvaliaPartnerClient(doc)
    r = client.configure_webhook(url, DEFAULT_EVENT_TYPES, include_child_accounts=children)

    ok = r.status_code in (200, 201, 204)
    try:
        body = r.json() if r.content else {}
    except ValueError:
        body = {}
    data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
    signing_secret = data.get("signingSecret")
    webhook_id = data.get("id")

    if ok and signing_secret:
        # Password field — set + save so Frappe stores it encrypted.
        doc.webhook_secret = signing_secret
        doc.save(ignore_permissions=True)
        secret_note = _(" Signing secret captured and stored.")
    elif ok:
        secret_note = _(" (No new signing secret returned — the stored one is kept.)")
    else:
        secret_note = ""

    if ok:
        message = _("Webhook registered for {0} account(s). Qvalia will POST events to {1}.{2}").format(
            len(children), url, secret_note
        )
    else:
        message = _("Qvalia rejected the webhook (HTTP {0}): {1}").format(r.status_code, str(body)[:300])

    doc.db_set("last_test_status", "Passed" if ok else "Failed")
    doc.db_set("last_test_on", now_datetime())
    doc.db_set(
        "last_test_response", message + (f"\nwebhookId: {webhook_id}" if webhook_id else "")
    )
    return {
        "status": "success" if ok else "error",
        "message": message,
        "http_status": r.status_code,
        "url": url,
        "webhook_id": webhook_id,
    }


# ---------------------------------------------------------------- per-company webhook
@frappe.whitelist()
def configure_company_webhook(company):
    """Configure Webhook on a Company's E-Invoice Config tab: register (or
    replace) THIS company's own webhook with Qvalia, using the company's own
    API key when it has one. Qvalia returns the signing secret only on the
    first create; it is captured onto the backing E-Invoice Settings row (and
    shown, read-only, on the Company tab)."""
    from einvoice_model_app.core.einvoice_config import get_backing_row
    from einvoice_model_app.countries.ae.providers.qvalia.client import get_partner_settings

    frappe.has_permission("Company", "write", doc=company, throw=True)
    row = get_backing_row(company)
    if not row:
        frappe.throw(_("Fill the E-Invoice Config tab for {0} and save before configuring its webhook.").format(company))

    account = (row.get("client_id") or "").strip()
    if not account:
        frappe.throw(_("Set the Account Reg. No (Client ID) on {0}'s E-Invoice Config tab first.").format(company))

    url = listener_url()

    # Registering a webhook is a PARTNER-scoped action (/partner/{p}/account/{a}
    # /webhook/configure needs the Partner account + `webhook` scope). A company's
    # own account key can't do it. So this button only works on a site that holds
    # the partner key in Qvalia Partner Settings. An account-key-only site
    # registers the webhook in the MODEL portal instead and pastes the signing
    # key into the Webhook Secret field on this tab.
    partner_key = get_partner_settings().get_password("api_key", raise_exception=False)
    if not partner_key:
        frappe.throw(
            _(
                "This site has no partner API key, so it can't register a webhook through the API. "
                "Register {0}'s webhook in the MODEL portal (Companies > {0} > Webhooks): set the "
                "Endpoint URL to\n{1}\ntick the event types and Create signing key, Save, then paste "
                "the signing key the portal shows into the Webhook Secret field on this tab and save. "
                "(Without a webhook, incoming documents are still polled every 15 minutes.)"
            ).format(account, url)
        )

    # Use the PARTNER key (not the company key) for the partner-scoped call.
    client = QvaliaPartnerClient(account_reg_no=account)
    r = client.configure_account_webhook(account, url, DEFAULT_EVENT_TYPES)

    ok = r.status_code in (200, 201, 204)
    try:
        body = r.json() if r.content else {}
    except ValueError:
        body = {}
    data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
    signing_secret = data.get("signingSecret")
    webhook_id = data.get("id")

    if ok:
        row.webhook_url = url
        if webhook_id:
            row.webhook_uuid = webhook_id
        if signing_secret:
            row.webhook_secret = signing_secret
            secret_note = _(" Signing secret captured and stored.")
        else:
            secret_note = _(" (No new signing secret returned — the stored one is kept.)")
        message = _("Webhook registered for {0}. Qvalia will POST this company's events to {1}.{2}").format(
            account, url, secret_note
        )
    else:
        secret_note = ""
        message = _("Qvalia rejected the webhook (HTTP {0}): {1}").format(r.status_code, str(body)[:300])

    row.last_test_status = "Passed" if ok else "Failed"
    row.last_test_on = now_datetime()
    row.last_test_response = message + (f"\nwebhookId: {webhook_id}" if webhook_id else "")
    row.flags.ignore_permissions = True
    row.save()

    # Push the webhook fields back onto the Company tab.
    company_doc = frappe.get_doc("Company", company)
    company_doc.flags.ignore_permissions = True
    from einvoice_model_app.core.einvoice_config import _read_back

    _read_back(company_doc, row)

    return {"status": "success" if ok else "error", "message": message, "http_status": r.status_code, "webhook_id": webhook_id}
