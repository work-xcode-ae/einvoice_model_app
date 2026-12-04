"""Qvalia provider adapter for einvoice_model_app (UAE, PINT-AE).

Phase 0-1: authentication, the "Test Auth" check, and sending Sales Invoices
(and sales credit notes). Status sync, document download, webhooks and
incoming import are added in later phases; until then the inherited
BaseAdapter methods raise a clear "not supported" message rather than a
traceback.

Model:
  * Shared partner credentials live once in Qvalia Partner Settings.
  * Each company's E-Invoice Settings selects Provider = "Qvalia" and holds
    that company's Qvalia account registration number in ``client_id``.
  * Every call is made under the partner prefix
    /partner/{partnerRegNo}/transaction/{accountRegNo}/...
    so one partner API key serves every company.
"""

import base64
import binascii
import re
import uuid

import frappe
from frappe import _
from frappe.utils import now_datetime

from einvoice_model_app.core.base import BaseAdapter
from einvoice_model_app.countries.ae.providers.qvalia.client import QvaliaPartnerClient

# Outgoing document paths, appended to
# /partner/{partnerRegNo}/transaction/{accountRegNo}/
INVOICES = "invoices/outgoing"
CREDIT_NOTES = "creditnotes/outgoing"
INVOICES_STATUS = "invoices/outgoing/status"
CREDIT_NOTES_STATUS = "creditnotes/outgoing/status"
# Self-billed documents (buyer issues on the supplier's behalf): a Purchase
# Invoice goes out as a self-billed invoice / credit note.
SELF_BILLED_INVOICES = "selfbillinginvoices/outgoing"
SELF_BILLED_CREDIT_NOTES = "selfbillingcreditnotes/outgoing"
SELF_BILLED_INVOICES_STATUS = "selfbillinginvoices/outgoing/status"
SELF_BILLED_CREDIT_NOTES_STATUS = "selfbillingcreditnotes/outgoing/status"
DOWNLOAD = "document/download"

# Qvalia document status -> einvoice_model_app reporting status. "processed"
# means delivered and finalized (confirmed with Qvalia). The TDD reported to
# the FTA is a separate message with its own status, handled in a later phase.
STATUS_MAP = {
    "processed": "reported",
    "processed_with_warning": "reported",
    "pending": None,
    "delayed": None,
    "warning": None,
    "error": "failed",
    "rejected": "rejected",
}


def _json_or_text(response):
    try:
        return response.json()
    except Exception:
        return response.text


def _xml_text(xml, tag):
    """First <tag>...</tag> value from an XML string, or None."""
    if not isinstance(xml, str):
        return None
    m = re.search(rf"<{tag}>\s*([^<]+?)\s*</{tag}>", xml)
    return m.group(1).strip() if m else None


def _maybe_b64_decode(raw):
    """Return decoded bytes if ``raw`` is base64 text, else ``raw`` as bytes.

    Qvalia's download may return the document already decoded, or as base64
    text, or as JSON wrapping base64 — the adapter normalises all three."""
    if isinstance(raw, bytes):
        text = raw.strip()
        # A real PDF / XML starts with %PDF or <; leave those as-is.
        if text[:1] in (b"%", b"<", b"P") and not text[:4].isalnum():
            return raw
        try:
            return base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError):
            return raw
    if isinstance(raw, str):
        try:
            return base64.b64decode(raw.strip(), validate=True)
        except (binascii.Error, ValueError):
            return raw.encode("utf-8")
    return raw


class QvaliaAdapter(BaseAdapter):
    # Documents are final only after Qvalia reports delivery, so don't try to
    # fetch the XML/PDF synchronously on submit.
    AUTO_FETCH_DOCUMENTS_ON_SUBMIT = False

    # Qvalia authenticates with the partner API key held in Qvalia Partner
    # Settings, not with per-row credentials. The E-Invoice Settings row only
    # needs the company's accountRegNo (Client ID), so don't require an API
    # Key / Client Secret on it.
    USES_SETTINGS_CREDENTIALS = False

    # ---------------------------------------------------------- wiring
    @property
    def client(self):
        if not getattr(self, "_client", None):
            self._client = QvaliaPartnerClient()
        return self._client

    @property
    def account_reg_no(self):
        """The company's Qvalia account registration number (accountRegNo),
        stored on E-Invoice Settings.client_id."""
        acct = (self.settings.get("client_id") or "").strip()
        if not acct:
            frappe.throw(
                _("Set this company's Qvalia Account Reg. No (in the Client ID field) on E-Invoice Settings.")
            )
        return acct

    def _transaction_path(self, suffix):
        """/partner/{partnerRegNo}/transaction/{accountRegNo}/<suffix>"""
        return f"/partner/{self.client.partner_reg_no}/transaction/{self.account_reg_no}/{suffix.lstrip('/')}"

    # ---------------------------------------------------------- auth
    def get_base_url(self):
        return self.client.base_url()

    def get_auth_headers(self, extra=None):
        return self.client.auth_headers(extra)

    def _fetch_token(self):
        return self.client.fetch_token()

    def verify_auth(self):
        """"Test Auth" button: confirm the partner credentials work and that
        this company's Qvalia account is reachable over the API."""
        ok, message = False, ""
        try:
            r = self.client.get_account(self.account_reg_no)
            if r.status_code == 200:
                ok = True
                message = _("Connection OK — Qvalia account {0} is reachable.").format(self.account_reg_no)
            elif r.status_code in (401, 403):
                message = _("Qvalia rejected the partner credentials. Check Qvalia Partner Settings.")
            elif r.status_code == 404:
                message = _(
                    "Qvalia account {0} was not found, or API integration is not enabled on it "
                    "(appFeatures.apiIntegration)."
                ).format(self.account_reg_no)
            else:
                message = _("Unexpected response HTTP {0}: {1}").format(r.status_code, (r.text or "")[:300])
        except Exception as e:
            frappe.log_error(frappe.get_traceback(), "Qvalia Verify Error")
            message = str(e)

        self.settings.db_set("last_test_status", "Passed" if ok else "Failed")
        self.settings.db_set("last_test_on", now_datetime())
        return {"status": "success" if ok else "error", "message": message, "response": message}

    # ---------------------------------------------------------- send (phase 1 + 3)
    @staticmethod
    def _outgoing_suffix(doc):
        """Which outgoing endpoint this document goes to:
        - Sales Invoice      -> invoices/outgoing   (creditnotes/outgoing if is_return)
        - Purchase Invoice   -> selfbillinginvoices/outgoing   (selfbillingcreditnotes
          /outgoing if is_return) — a purchase invoice is sent as a self-billed
          document (the buyer issues it on the supplier's behalf)."""
        is_return = doc.get("is_return")
        if doc.doctype == "Purchase Invoice":
            return SELF_BILLED_CREDIT_NOTES if is_return else SELF_BILLED_INVOICES
        return CREDIT_NOTES if is_return else INVOICES

    def _idempotency_key(self, doc):
        """Stable key per invoice, so a retry replays Qvalia's first response
        instead of creating a duplicate. Matches Qvalia's ^[\\w.:@+-]+$ rule."""
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"qvalia:{doc.doctype}:{doc.name}"))

    def submit_invoice(self, doctype, doc, json_data=None):
        """Build the PINT-AE UBL and POST it to Qvalia.

        Sales Invoices go out as invoices / credit notes; Purchase Invoices go
        out as self-billed invoices / credit notes. The builder (via BaseAdapter
        .build_ubl) already sets the self-billing profile and parties for a
        Purchase Invoice; the endpoint is chosen by _outgoing_suffix.
        """
        if doctype not in ("Sales Invoice", "Purchase Invoice"):
            self._not_supported(_("Submitting {0} through Qvalia").format(doctype))

        xml = self.build_ubl(doc)
        # save_outgoing_payload stores JSON, so wrap the XML we actually send.
        self.save_outgoing_payload(
            doc, {"content_type": "application/xml", "ubl_xml": xml.decode("utf-8")}
        )

        path = self._transaction_path(self._outgoing_suffix(doc))
        headers = {
            "Content-Type": "application/xml",
            "Idempotency-Key": self._idempotency_key(doc),
        }
        r = self.client.request("POST", path, data=xml, headers=headers)
        return r.status_code, _json_or_text(r)

    def parse_submit_response(self, status_code, response_data):
        """Pull the integration id and success flag out of Qvalia's response.

        Success: 200/201 with a body, or 204 (accepted, no body). A 409 means
        the document was already sent (same Idempotency-Key or document id);
        Qvalia returns the original integration id in metadata, so treat it as
        success and keep that id.
        """
        integration_id = None
        status_text = ""
        if isinstance(response_data, dict):
            body = response_data
            data = body.get("data") if isinstance(body.get("data"), dict) else {}
            metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
            integration_id = (
                data.get("integrationId")
                or body.get("integrationId")
                or metadata.get("integrationId")
            )
            status_text = (body.get("status") or "").lower()
        elif isinstance(response_data, str):
            # Qvalia's submit endpoint answers in XML, e.g.
            # <success><integrationId>...</integrationId></success> or <error>...
            integration_id = _xml_text(response_data, "integrationId")
            if re.search(r"<\s*error\b", response_data, re.IGNORECASE):
                status_text = "error"

        success = False
        if status_code in (200, 201, 204):
            success = status_text != "error"
        elif status_code == 409 and integration_id:
            # Already submitted — idempotent, not an error.
            success = True

        return {
            "document_id": integration_id,
            "reporting_status": None,
            "exchange_status": None,
            "success": success,
        }

    # ---------------------------------------------------------- status (phase 2a)
    @staticmethod
    def _status_suffix(doc):
        """The status endpoint matching this document's outgoing endpoint
        (self-billed for a Purchase Invoice)."""
        is_return = doc.get("is_return")
        if doc.doctype == "Purchase Invoice":
            return SELF_BILLED_CREDIT_NOTES_STATUS if is_return else SELF_BILLED_INVOICES_STATUS
        return CREDIT_NOTES_STATUS if is_return else INVOICES_STATUS

    def get_document_status(self, doctype, doc):
        """Ask Qvalia for the current delivery status of a document we sent.

        Looks it up by the integration id stored on the invoice
        (``custom_document_id``), via
        GET .../{invoices|creditnotes}/outgoing/status?integrationId=...&includeRead=true.
        Returns {"http_status": <int>, "response": <body>} for the shared
        "Get Document Status" flow; ``response`` may be a dict (JSON) or a
        string (XML), both handled by get_status_from_document_status.
        """
        integration_id = (doc.get("custom_document_id") or "").strip()
        if not integration_id:
            frappe.throw(
                _("This document has no Qvalia integration id yet — submit it to Qvalia first.")
            )

        path = self._transaction_path(self._status_suffix(doc))
        params = {"integrationId": integration_id, "includeRead": "true"}
        r = self.client.request("GET", path, params=params)
        return {"http_status": r.status_code, "response": _json_or_text(r)}

    def get_status_from_document_status(self, body):
        """Map Qvalia's status payload to an einvoice_model_app reporting status.

        JSON shape: data[].metadata.status.status (pending/delayed/warning/
        processed/processed_with_warning/error/rejected). Qvalia may also
        answer in XML (<status>processed</status>), so handle both; an
        unknown or missing status returns None (still pending)."""
        status_text = None
        if isinstance(body, dict):
            data = body.get("data")
            if isinstance(data, list) and data:
                first = data[0] if isinstance(data[0], dict) else {}
                metadata = first.get("metadata") if isinstance(first.get("metadata"), dict) else {}
                status_obj = metadata.get("status") if isinstance(metadata.get("status"), dict) else {}
                status_text = status_obj.get("status") or first.get("status")
            elif isinstance(data, dict):
                metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
                status_obj = metadata.get("status") if isinstance(metadata.get("status"), dict) else {}
                status_text = status_obj.get("status") or data.get("status")
            else:
                status_text = body.get("status")
        elif isinstance(body, str):
            status_text = _xml_text(body, "status")

        if not status_text:
            return None
        return STATUS_MAP.get(status_text.strip().lower())

    # ---------------------------------------------------------- download (phase 2b)
    @staticmethod
    def _download_type(doc):
        is_return = doc.get("is_return")
        if doc.doctype == "Purchase Invoice":
            return "selfbillingcreditnote" if is_return else "selfbillinginvoice"
        return "creditnote" if is_return else "invoice"

    def _download(self, doc, fmt):
        """GET .../document/download?type=&integrationId=&format= — the signed
        document Qvalia produced, once it has been delivered."""
        integration_id = (doc.get("custom_document_id") or "").strip()
        if not integration_id:
            frappe.throw(_("This document has no Qvalia integration id yet — submit it first."))
        path = self._transaction_path(DOWNLOAD)
        params = {"type": self._download_type(doc), "integrationId": integration_id, "format": fmt}
        r = self.client.request("GET", path, params=params)
        if r.status_code != 200:
            frappe.throw(
                _("Qvalia document download failed (HTTP {0}): {1}").format(r.status_code, (r.text or "")[:300])
            )
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype:
            body = r.json() if r.content else {}
            data = body.get("data") if isinstance(body, dict) else None
            payload = data.get("content") if isinstance(data, dict) else (data if isinstance(data, str) else None)
            if payload is None and isinstance(body, dict):
                payload = body.get("content")
            return _maybe_b64_decode(payload if payload is not None else r.content)
        return _maybe_b64_decode(r.content)

    def get_document_pdf(self, doctype, doc):
        """A rendered PDF of the document.

        When the profile defines a Qvalia PDF format, download it from Qvalia.
        Otherwise fall back to ERPNext's own print format: Qvalia's PDF
        transforms (Factur-X / ZUGFeRD / XRechnung) are CII / EN16931-based and
        don't apply to UAE PINT (UAE VAT ids have no ISO country prefix, so the
        transform fails BR-CO-09), so for UAE the PDF is the ERPNext print."""
        fmt = getattr(self.profile, "download_pdf_format", None)
        if fmt:
            return self._download(doc, fmt)
        return self._erpnext_print_pdf(doctype, doc)

    def _erpnext_print_pdf(self, doctype, doc):
        """Render the invoice to PDF using ERPNext's own print format (the
        document's print_format if set, otherwise the system default)."""
        print_format = getattr(doc, "print_format", None) or None
        try:
            return frappe.get_print(
                doctype, doc.name, print_format=print_format, as_pdf=True
            )
        except Exception:
            frappe.log_error(frappe.get_traceback(), "E-Invoice ERPNext Print PDF Error")
            frappe.throw(
                _(
                    "Couldn't render the invoice PDF from ERPNext's print format. "
                    "Open the invoice and use Print / PDF, or check that a print "
                    "format is configured for {0}."
                ).format(doctype),
                title=_("PDF not available"),
            )

    def get_document_xml(self, doctype, doc):
        """The delivered Peppol UBL XML. Qvalia's download format for it is
        ``peppol`` (profile-overridable via download_xml_format)."""
        fmt = getattr(self.profile, "download_xml_format", None) or "peppol"
        return self._download(doc, fmt)

    # ---------------------------------------------------------- webhook (phase 2b)
    # Qvalia's webhook is PARTNER-level, configured once on Qvalia Partner
    # Settings (see providers/qvalia/webhook.py), not per E-Invoice Settings
    # row, so the per-row register/subscribe/delete buttons don't apply here.
    def register_webhook(self):
        self._not_supported(
            _("Per-company webhook registration (use Configure Webhook on Qvalia Partner Settings)")
        )

    # ---------------------------------------------------------- later phases
    # parse_incoming_invoice                                  -> phase 4 (incoming)
    # are inherited from BaseAdapter and raise a clear "not supported"
    # message until implemented.
