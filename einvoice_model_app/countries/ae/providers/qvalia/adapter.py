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

# Status endpoints for each outgoing document type.
INVOICES_STATUS = "invoices/outgoing/status"
CREDIT_NOTES_STATUS = "creditnotes/outgoing/status"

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

    # ---------------------------------------------------------- send (phase 1)
    @staticmethod
    def _outgoing_suffix(doc):
        """A sales credit note (is_return) goes to creditnotes/outgoing; a
        normal Sales Invoice to invoices/outgoing."""
        return CREDIT_NOTES if doc.get("is_return") else INVOICES

    def _idempotency_key(self, doc):
        """Stable key per invoice, so a retry replays Qvalia's first response
        instead of creating a duplicate. Matches Qvalia's ^[\\w.:@+-]+$ rule."""
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"qvalia:{doc.doctype}:{doc.name}"))

    def submit_invoice(self, doctype, doc, json_data=None):
        """Build the PINT-AE UBL for a Sales Invoice and POST it to Qvalia.

        Purchase Invoices (self-billed) are added in phase 3; routing them
        here would send them to the wrong endpoint, so they are refused for
        now with a clear message.
        """
        if doctype != "Sales Invoice":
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
        body = response_data if isinstance(response_data, dict) else {}
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}

        integration_id = (
            data.get("integrationId")
            or body.get("integrationId")
            or metadata.get("integrationId")
        )

        success = False
        if status_code in (200, 201, 204):
            success = (body.get("status") or "").lower() != "error"
        elif status_code == 409 and integration_id:
            # Already submitted — idempotent, not an error.
            success = True

        return {
            "document_id": integration_id,
            "reporting_status": None,
            "exchange_status": None,
            "success": success,
        }

    # ---------------------------------------------------------- status (phase 2)
    @staticmethod
    def _status_suffix(doc):
        """A sales credit note (is_return) is tracked under
        creditnotes/outgoing/status; a Sales Invoice under
        invoices/outgoing/status."""
        return CREDIT_NOTES_STATUS if doc.get("is_return") else INVOICES_STATUS

    def get_document_status(self, doctype, doc):
        """Ask Qvalia for the delivery status of a document already submitted.

        Called by the 5-minute status sync and the "Get Status" button. The
        integration id returned at submit is stored on the invoice in
        ``custom_document_id``; we query by it. Returns the raw response for
        the engine to store, alongside the HTTP status.
        """
        integration_id = (doc.get("custom_document_id") or "").strip()
        if not integration_id:
            frappe.throw(
                _("No Qvalia integration id on {0} yet — submit it first.").format(doc.get("name"))
            )

        path = self._transaction_path(self._status_suffix(doc))
        params = {"integrationId": integration_id, "includeRead": "true"}
        r = self.client.request("GET", path, params=params)
        return {"http_status": r.status_code, "response": _json_or_text(r)}

    def get_status_from_document_status(self, body):
        """Map Qvalia's status payload to an einvoice_model_app reporting
        status. Qvalia returns ``{"data": [{"metadata": {"status":
        {"status": "processed"}}}]}`` (a list, or a single object). A value
        not yet final (pending/delayed/warning) maps to ``None`` so the sync
        keeps polling.
        """
        if isinstance(body, str):
            return None
        if not isinstance(body, dict):
            return None

        rows = body.get("data")
        row = None
        if isinstance(rows, list):
            row = rows[0] if rows else None
        elif isinstance(rows, dict):
            row = rows
        if row is None:
            # Some responses put the status at the top level.
            row = body

        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        status_obj = metadata.get("status") if isinstance(metadata.get("status"), dict) else {}
        raw = (status_obj.get("status") or row.get("status") or "").strip().lower()
        return STATUS_MAP.get(raw)

    # ---------------------------------------------------------- later phases
    # register_webhook / get_webhook_listener_url / ...       -> phase 2 (webhooks)
    # get_document_xml / get_document_pdf                     -> phase 2 (download)
    # parse_incoming_invoice                                  -> phase 4 (incoming)
    # are inherited from BaseAdapter and raise a clear "not supported"
    # message until implemented.
    #
    # Fetching the signed XML/PDF needs the exact shape of Qvalia's
    # document/download response, which we confirm against the live sandbox,
    # so don't let the status sync try to attach documents yet.
    ATTACH_DOCUMENTS_IN_SYNC = False
