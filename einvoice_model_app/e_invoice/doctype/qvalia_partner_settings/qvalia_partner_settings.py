"""Qvalia Partner Settings — shared partner credentials (single doctype).

Holds the one partner account's registration number, API key, base URL and
webhook secret used by every company that sends through Qvalia. Per-company
configuration (Provider = Qvalia, the client's accountRegNo) stays on
E-Invoice Settings.
"""

import frappe
from frappe.model.document import Document
from frappe.utils import now_datetime

from einvoice_model_app.countries.ae.providers.qvalia.client import QvaliaPartnerClient


class QvaliaPartnerSettings(Document):
    pass


@frappe.whitelist()
def test_connection():
    """Partner-level auth check for the "Test Connection" button: call
    GET /partner/{partnerRegNo}/account with the stored credentials and report
    whether Qvalia accepts them. Needs System Manager (write on the single)."""
    doc = frappe.get_single("Qvalia Partner Settings")
    doc.check_permission("write")

    client = QvaliaPartnerClient(doc)
    ok, message = False, ""
    try:
        r = client.list_accounts(limit=1)
        if r.status_code == 200:
            ok = True
            message = "Connection OK — Qvalia accepted the partner credentials."
        elif r.status_code in (401, 403):
            message = "Qvalia rejected the credentials. Check the Partner Reg. No and API Key."
        else:
            message = f"Unexpected response HTTP {r.status_code}: {(r.text or '')[:300]}"
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "Qvalia Partner Test Error")
        message = str(e)

    doc.db_set("last_test_status", "Passed" if ok else "Failed")
    doc.db_set("last_test_on", now_datetime())
    doc.db_set("last_test_response", message)
    return {"status": "success" if ok else "error", "message": message}
