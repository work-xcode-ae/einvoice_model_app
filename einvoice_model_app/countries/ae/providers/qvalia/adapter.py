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

# Incoming (received) documents. The list endpoint returns everything;
# ``/readinvoices`` returns only unread messages and auto-marks them read
# (Qvalia Transaction API). Response: {"status":..,"data":[{"integrationId":..,
# "Invoice"|"CreditNote": {..the document..}}]}.
INCOMING_INVOICES = "invoices/incoming"
INCOMING_CREDIT_NOTES = "creditnotes/incoming"
INCOMING_READ_SEGMENT = "readinvoices"
# The data-item key that carries the document, by message type.
INCOMING_DOC_KEY = {"invoices": "Invoice", "creditnotes": "CreditNote"}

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


# ---------------------------------------------------------- incoming UBL parsing
# A small, format-agnostic tree so one extractor serves both raw UBL XML and
# Qvalia's xml-to-json representation. Each node is {"text": str|None,
# "kids": {local_name: [node, ...]}}. Namespaces / prefixes are stripped.
def _localname(tag):
    tag = str(tag)
    if "}" in tag:  # "{ns}Local"
        tag = tag.split("}", 1)[1]
    if ":" in tag:  # "cbc:Local"
        tag = tag.split(":", 1)[1]
    return tag


def _xml_node(elem):
    node = {"text": (elem.text or "").strip() or None, "kids": {}}
    for child in elem:
        node["kids"].setdefault(_localname(child.tag), []).append(_xml_node(child))
    return node


def _json_node(obj):
    """Normalise one Qvalia xml-to-json value into a tree node. Handles plain
    scalars, the {"_": text, "$": attrs} convention, and nested objects/lists."""
    node = {"text": None, "kids": {}}
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == "$":  # attributes
                continue
            if key == "_":  # text content
                node["text"] = (str(value).strip() or None) if value is not None else None
                continue
            ln = _localname(key)
            for item in (value if isinstance(value, list) else [value]):
                node["kids"].setdefault(ln, []).append(_json_node(item))
    elif obj is not None:
        node["text"] = str(obj).strip() or None
    return node


def _kid(node, name):
    kids = node["kids"].get(name) if node else None
    return kids[0] if kids else None


def _kids(node, name):
    return (node["kids"].get(name) if node else None) or []


def _node_text(node, *names):
    for name in names:
        node = _kid(node, name)
        if node is None:
            return None
    return node["text"] if node else None


def _incoming_num(val):
    if val is None:
        return None
    try:
        return float(str(val).strip())
    except (TypeError, ValueError):
        return None


def _extract_incoming(root, is_credit_note):
    """Common-shape dict from a normalised UBL Invoice/CreditNote node."""
    party = None
    asp = _kid(root, "AccountingSupplierParty")
    if asp:
        party = _kid(asp, "Party")

    supplier_name = _node_text(party, "PartyLegalEntity", "RegistrationName") or _node_text(
        party, "PartyName", "Name"
    )
    vat_number = _node_text(party, "PartyTaxScheme", "CompanyID") or _node_text(
        party, "PartyLegalEntity", "CompanyID"
    )

    line_tag = "CreditNoteLine" if is_credit_note else "InvoiceLine"
    qty_tag = "CreditedQuantity" if is_credit_note else "InvoicedQuantity"

    lines = []
    for ln in _kids(root, line_tag):
        item = _kid(ln, "Item")
        name = _node_text(item, "Name")
        lines.append({
            "name": name,
            "description": _node_text(item, "Description") or name,
            "qty": _incoming_num(_node_text(ln, qty_tag)) or 1,
            "uom": None,  # unitCode is an attribute; importer defaults to Nos
            "rate": _incoming_num(_node_text(ln, "Price", "PriceAmount")),
            "amount": _incoming_num(_node_text(ln, "LineExtensionAmount")),
            "vat_rate": _incoming_num(_node_text(item, "ClassifiedTaxCategory", "Percent")),
        })

    return {
        "supplier_name": supplier_name,
        "vat_number": vat_number,
        "posting_date": _node_text(root, "IssueDate"),
        "due_date": _node_text(root, "DueDate"),
        "currency": _node_text(root, "DocumentCurrencyCode"),
        "document_id": _node_text(root, "ID"),
        "conversion_rate": None,
        "payment_means_code": _node_text(root, "PaymentMeans", "PaymentMeansCode"),
        "is_credit": bool(is_credit_note),
        "lines": lines,
    }


def _parse_incoming_ubl_xml(text):
    # Incoming XML is external; parse it with defused settings (no external
    # entities / DTDs) to avoid XXE and billion-laughs. Fall back to the stdlib
    # parser with the same hardening if defusedxml isn't installed.
    try:
        from defusedxml.ElementTree import fromstring as _fromstring
    except ImportError:
        import xml.etree.ElementTree as _ET

        def _fromstring(src):
            parser = _ET.XMLParser()
            # Disable entity expansion on the underlying expat parser.
            try:
                parser.parser.DefaultHandler = lambda data: None
                parser.entity = {}
            except Exception:
                pass
            return _ET.fromstring(src, parser=parser)

    try:
        root_el = _fromstring(text)
    except Exception:
        return {}
    return _extract_incoming(_xml_node(root_el), _localname(root_el.tag) == "CreditNote")


def _parse_incoming_ubl_json(obj):
    root = _json_node(obj)
    # Unwrap if the object is still {"Invoice": {...}} / {"CreditNote": {...}}.
    for wrap in ("Invoice", "CreditNote"):
        inner = _kid(root, wrap)
        if inner is not None:
            return _extract_incoming(inner, wrap == "CreditNote")
    is_cn = bool(root["kids"].get("CreditNoteLine"))
    return _extract_incoming(root, is_cn)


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
            # Prefer this company's own Qvalia API key (from its E-Invoice
            # Config tab); fall back to the partner key when it has none.
            account_key = None
            try:
                account_key = self.settings.get_password("api_key", raise_exception=False)
            except Exception:
                account_key = None
            self._client = QvaliaPartnerClient(
                account_api_key=account_key,
                account_reg_no=(self.settings.get("client_id") or "").strip() or None,
            )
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
        """"Test Connection" button: confirm the credentials reach this
        company's Qvalia account.

        A per-company API key is scoped to that account's transaction (and
        webhook) endpoints, and is usually NOT allowed on the partner's
        account-management endpoint. So probe the transaction endpoint the key
        is actually used for; fall back to the account-management endpoint only
        when the partner key is in use."""
        account_key = self.client.using_account_key
        cred_label = _("API Key on this company's E-Invoice Config tab") if account_key else _("partner API Key on Qvalia Partner Settings")
        ok, message = False, ""
        diag = []
        try:
            # For a per-company key, run a one-shot probe matrix so we can see
            # EXACTLY which path + auth Qvalia accepts for an account-scoped key.
            # A per-company key is account-scoped, so it may not be allowed on the
            # partner-prefixed proxy path (/partner/{p}/transaction/{a}/...) at
            # all; the bare Transaction API path (/transaction/{a}/...) may be the
            # one it's authorised for. We don't print the token or the key.
            if account_key:
                import requests as _rq
                from .client import _extract_token

                base = self.client.base_url()
                raw_key = self.client._api_key()

                # 1) Token exchange: reveal the response SHAPE (not the value).
                tr = _rq.post(
                    f"{base}/token/{self.account_reg_no}",
                    headers={"Authorization": raw_key},
                    timeout=30,
                )
                diag.append(f"POST /token/{self.account_reg_no} -> HTTP {tr.status_code}")
                token = None
                try:
                    tbody = tr.json() if tr.content else {}
                except ValueError:
                    tbody = {}
                if isinstance(tbody, dict):
                    diag.append("  token resp keys: " + ",".join(tbody.keys()))
                    d = tbody.get("data")
                    if isinstance(d, dict):
                        diag.append("  token data keys: " + ",".join(d.keys()))
                    elif d is not None:
                        diag.append(f"  token data type: {type(d).__name__}")
                    token = _extract_token(tbody)
                if not token and tr.text and not tr.text.lstrip().startswith("{"):
                    token = tr.text.strip()
                if token:
                    parts = str(token).count(".") + 1
                    diag.append(f"  extracted token: len={len(str(token))}, dot-parts={parts}")
                else:
                    diag.append("  extracted token: NONE")

                bearer = {"Authorization": f"Bearer {token}"} if token else None
                rawh = {"Authorization": raw_key}
                partner_path = f"{base}/partner/{self.client.partner_reg_no}/transaction/{self.account_reg_no}/invoices/outgoing"
                bare_path = f"{base}/transaction/{self.account_reg_no}/invoices/outgoing"

                # 2) Probe matrix: {partner-prefixed, bare} x {Bearer, raw key}.
                probes = []
                if bearer:
                    probes.append(("A partner+Bearer", partner_path, bearer))
                probes.append(("B partner+raw", partner_path, rawh))
                if bearer:
                    probes.append(("C bare+Bearer", bare_path, bearer))
                probes.append(("D bare+raw", bare_path, rawh))

                r = None
                for label, url, hdrs in probes:
                    try:
                        pr = _rq.get(url, headers=hdrs, params={"limit": 1}, timeout=30)
                    except Exception as pe:
                        diag.append(f"{label} -> ERROR {pe}")
                        continue
                    note = ""
                    if pr.status_code not in (200, 204):
                        note = " " + (pr.text or "")[:120].replace("\n", " ")
                    diag.append(f"{label} -> HTTP {pr.status_code}{note}")
                    if pr.status_code in (200, 204) and r is None:
                        r = pr
                        diag.append(f"  >> WORKING COMBO: {label}")
                if r is None:
                    # none worked; keep the partner+Bearer (or first) result for
                    # the headline status line
                    r = _rq.get(partner_path, headers=bearer or rawh, params={"limit": 1}, timeout=30)
            else:
                r = self.client.get_account(self.account_reg_no)
                diag.append(f"GET account/{self.account_reg_no} -> HTTP {r.status_code}")

            if r.status_code in (200, 204):
                ok = True
                message = _("Connection OK — Qvalia account {0} is reachable.").format(self.account_reg_no)
            elif r.status_code in (401, 403):
                message = _("Qvalia rejected the credentials (HTTP {0}). Check the {1}.").format(
                    r.status_code, cred_label
                )
                diag.append(f"response body: {(r.text or '')[:300]}")
            elif r.status_code == 404:
                message = _(
                    "Qvalia account {0} was not found, or API integration is not enabled on it "
                    "(appFeatures.apiIntegration in the portal)."
                ).format(self.account_reg_no)
            else:
                message = _("Unexpected response HTTP {0}: {1}").format(r.status_code, (r.text or "")[:300])
        except Exception as e:
            frappe.log_error(frappe.get_traceback(), "Qvalia Verify Error")
            message = str(e)

        detail = message + ("\n\n" + "\n".join(diag) if diag else "")
        self.settings.db_set("last_test_status", "Passed" if ok else "Failed")
        self.settings.db_set("last_test_on", now_datetime())
        self.settings.db_set("last_test_response", detail)
        return {"status": "success" if ok else "error", "message": detail, "response": detail}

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
            _("Use the Configure Webhook button on the company's E-Invoice Config tab")
        )

    def get_webhook_listener_url(self):
        """This site's public listener Qvalia posts events to (same for every
        company). Keeps E-Invoice Settings.webhook_url populated on save."""
        from einvoice_model_app.countries.ae.providers.qvalia.webhook import listener_url

        try:
            return listener_url()
        except Exception:
            return None

    # ---------------------------------------------------------- incoming (phase 4)
    @staticmethod
    def _incoming_base(message_type):
        return INCOMING_CREDIT_NOTES if message_type == "creditnotes" else INCOMING_INVOICES

    def fetch_incoming(self, message_type="invoices", integration_id=None,
                       unread_only=False, include_read=True, limit=50):
        """Fetch received documents for this company's Qvalia account.

        ``unread_only`` uses the /readinvoices endpoint (returns only unread and
        auto-marks them read); otherwise the plain /incoming list is used.
        Returns a list of {"integration_id", "document_type", "document", "raw"}
        where ``document`` is the invoice object Qvalia returns under its type
        key ("Invoice"/"CreditNote")."""
        base = self._incoming_base(message_type)
        suffix = f"{base}/{INCOMING_READ_SEGMENT}" if unread_only else base
        params = {"limit": limit}
        if integration_id:
            params["integrationId"] = integration_id
        # includeRead only matters on the read endpoint; harmless otherwise.
        if include_read:
            params["includeRead"] = "true"

        path = self._transaction_path(suffix)
        r = self.client.request("GET", path, params=params)
        if r.status_code == 204 or not (r.content or b"").strip():
            return []
        if r.status_code != 200:
            frappe.throw(
                _("Qvalia incoming fetch failed (HTTP {0}): {1}").format(
                    r.status_code, (r.text or "")[:300]
                )
            )

        body = _json_or_text(r)
        doc_key = INCOMING_DOC_KEY.get(message_type, "Invoice")
        items = []
        data = body.get("data") if isinstance(body, dict) else body
        for entry in data if isinstance(data, list) else []:
            if not isinstance(entry, dict):
                continue
            integ = entry.get("integrationId") or entry.get("globalTransactionId")
            # The document sits under the type key; fall back to the first
            # nested object that isn't a known scalar field.
            document = entry.get(doc_key) or entry.get("Invoice") or entry.get("CreditNote")
            if document is None:
                for k, v in entry.items():
                    if k not in ("integrationId", "globalTransactionId", "documentId") and isinstance(v, (dict, list)):
                        document = v
                        break
            items.append({
                "integration_id": integ,
                "document_type": doc_key,
                "document": document,
                "raw": entry,
            })
        return items

    def parse_incoming_invoice(self, invoice):
        """Turn one received document (the object Qvalia returns, or UBL XML)
        into the common shape the shared import uses.

        PROVISIONAL: Qvalia's incoming JSON field layout isn't documented, so
        this walks the structure by UBL local-names and also handles raw UBL
        XML (which the PINT-AE builder here produces, so its shape is known).
        Validate against a real captured payload before relying on it."""
        if isinstance(invoice, (bytes, str)):
            text = invoice.decode("utf-8") if isinstance(invoice, bytes) else invoice
            if text.lstrip().startswith("<"):
                return _parse_incoming_ubl_xml(text)
            try:
                import json as _json
                invoice = _json.loads(text)
            except ValueError:
                return {}
        if not isinstance(invoice, dict):
            return {}
        return _parse_incoming_ubl_json(invoice)

    # parse is also reachable via the shared incoming import in core/incoming.py.
