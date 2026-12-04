"""Qvalia provider adapter for einvoice_erpgulf (UAE, PINT-AE).

Phase 0: authentication and the "Test Auth" check only. Sending, status
sync, document download, webhooks and incoming import are added in later
phases; until then the inherited BaseAdapter methods raise a clear
"not supported" message rather than a traceback.

Model:
  * Shared partner credentials live once in Qvalia Partner Settings.
  * Each company's E-Invoice Settings selects Provider = "Qvalia" and holds
    that company's Qvalia account registration number in ``client_id``.
  * Every call is made under the partner prefix
    /partner/{partnerRegNo}/transaction/{accountRegNo}/...
    so one partner API key serves every company.
"""

import frappe
from frappe import _
from frappe.utils import now_datetime

from einvoice_erpgulf.core.base import BaseAdapter
from einvoice_model_app.countries.ae.providers.qvalia.client import QvaliaPartnerClient


class QvaliaAdapter(BaseAdapter):
    # Documents are final only after Qvalia reports delivery, so don't try to
    # fetch the XML/PDF synchronously on submit.
    AUTO_FETCH_DOCUMENTS_ON_SUBMIT = False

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

    # ---------------------------------------------------------- later phases
    # submit_invoice / parse_submit_response            -> phase 1
    # get_document_status / get_status_from_...          -> phase 2
    # register_webhook / get_webhook_listener_url / ...  -> phase 2
    # get_document_xml / get_document_pdf                -> phase 2
    # parse_incoming_invoice                             -> phase 4
    # are inherited from BaseAdapter and raise a clear "not supported"
    # message until implemented.
