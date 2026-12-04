"""Incoming (received) e-invoices: import into E-Invoice Incoming Invoice and
create Purchase Invoices from them."""
import frappe
import json
from frappe import _
from frappe.utils.file_manager import save_file
from einvoice_model_app.core.provider_settings import get_active_provider_settings
from einvoice_model_app.core.registry import _providers, get_adapter

INCOMING_DOCTYPE = "E-Invoice Incoming Invoice"


# ----------------------------------------------------------------- capture
def _enabled_qvalia_companies():
    """Companies with an enabled Qvalia E-Invoice Settings row."""
    return frappe.get_all(
        "E-Invoice Settings",
        filters={"enabled": 1, "provider": "Qvalia"},
        pluck="company",
    )


def _company_for_account(account_reg_no):
    """The company whose Qvalia account (Client ID) is ``account_reg_no``."""
    if not account_reg_no:
        return None
    return frappe.db.get_value(
        "E-Invoice Settings",
        {"client_id": account_reg_no, "enabled": 1, "provider": "Qvalia"},
        "company",
    )


def _store_incoming_record(integration_id, document, document_type="Invoice", company=None):
    """Create an E-Invoice Incoming Invoice for a received document, storing the
    document content as a JSON file and the receiving company. Idempotent on the
    integration id; returns the record name if newly created, else None."""
    if not integration_id:
        return None
    if frappe.db.exists(INCOMING_DOCTYPE, {"document_id": integration_id}):
        return None

    doc = frappe.get_doc(
        {
            "doctype": INCOMING_DOCTYPE,
            "title": integration_id,
            "document_id": integration_id,
            "company": company,
            "status": "Not Submitted",
        }
    ).insert(ignore_permissions=True)

    if document is not None:
        content = json.dumps(document, indent=2, default=str)
        file_doc = save_file(
            fname=f"incoming-{integration_id}.json",
            content=content,
            dt=INCOMING_DOCTYPE,
            dn=doc.name,
            is_private=1,
        )
        doc.db_set("incoming_invoice_file", file_doc.file_url)
    frappe.db.commit()  # nosemgrep: frappe-manual-commit
    return doc.name


def fetch_incoming_from_qvalia(company=None, unread_only=False):
    """Pull received invoices + credit notes from Qvalia for one company (or
    every enabled Qvalia company) and store any not seen yet. Returns the count
    of newly stored records."""
    companies = [company] if company else _enabled_qvalia_companies()
    created = 0
    for comp in companies:
        if not comp:
            continue
        try:
            adapter = get_adapter(get_active_provider_settings(comp))
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Qvalia incoming: adapter")
            continue
        if not hasattr(adapter, "fetch_incoming"):
            continue
        for message_type in ("invoices", "creditnotes"):
            try:
                items = adapter.fetch_incoming(message_type=message_type, unread_only=unread_only)
            except Exception:
                frappe.log_error(frappe.get_traceback(), f"Qvalia incoming fetch: {message_type}")
                continue
            for it in items:
                if _store_incoming_record(
                    it.get("integration_id"), it.get("document"), it.get("document_type"), company=comp
                ):
                    created += 1
    return created


def capture_incoming_event(event):
    """Called from the webhook for a ``direction: incoming`` event: fetch that
    one document from Qvalia by its integration id and store it. Falls back to a
    stub record (no file) so the arrival is never lost."""
    integration_id = (
        event.get("integrationId") or event.get("globalTransactionId") or event.get("documentId")
    )
    if not integration_id:
        return None
    if frappe.db.exists(INCOMING_DOCTYPE, {"document_id": integration_id}):
        return None

    doc_type = (event.get("documentType") or "").lower()
    message_type = "creditnotes" if "creditnote" in doc_type else "invoices"
    company = _company_for_account(event.get("accountRegNo"))

    document, dtype = None, "CreditNote" if message_type == "creditnotes" else "Invoice"
    if company:
        try:
            adapter = get_adapter(get_active_provider_settings(company))
            items = adapter.fetch_incoming(
                message_type=message_type, integration_id=integration_id, include_read=True
            )
            for it in items:
                if it.get("integration_id") == integration_id or len(items) == 1:
                    document, dtype = it.get("document"), it.get("document_type") or dtype
                    break
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Qvalia incoming: fetch by id")
    return _store_incoming_record(integration_id, document, dtype, company=company)


def sync_incoming_invoices():
    """Scheduler backup to the webhook: pull any unread received documents for
    every enabled Qvalia company (readinvoices auto-marks them read)."""
    try:
        fetch_incoming_from_qvalia(unread_only=True)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Qvalia incoming: scheduler")


@frappe.whitelist()
def pull_incoming_invoices():
    """Button: refresh received documents from Qvalia for every enabled company,
    then report how many new ones were stored."""
    frappe.has_permission("Purchase Invoice", "create", throw=True)
    created = fetch_incoming_from_qvalia(unread_only=False)
    return {"created": created}


def _parse_with_adapter(company, invoice_json):
    """Read an incoming invoice JSON with the company's active provider's
    adapter. If that adapter can't find a supplier or lines in it (e.g. an
    older file from a different ASP), try the other registered adapters."""
    settings = get_active_provider_settings(company)
    tried = []

    def attempt(adapter):
        try:
            parsed = adapter.parse_incoming_invoice(invoice_json) or {}
        except (NotImplementedError, frappe.ValidationError):
            return None
        if (parsed.get("supplier_name") or parsed.get("vat_number")) and parsed.get("lines"):
            return parsed
        return None

    active = get_adapter(settings)
    tried.append(active.__class__)
    parsed = attempt(active)
    if parsed:
        return parsed

    # Other adapters of the same country (an older file from a previous provider)
    for dotted_path in _providers().get(active.profile.country_code, {}).values():
        adapter_class = frappe.get_attr(dotted_path)
        if adapter_class in tried:
            continue
        tried.append(adapter_class)
        parsed = attempt(adapter_class(settings, active.profile))
        if parsed:
            return parsed

    frappe.throw(_("Could not read supplier and invoice lines from this JSON file with any provider."))


def _payment_means_option(code):
    """Bare payment means code ("1", "30") -> the matching option of the
    Purchase Invoice Payment Means Codes field ("1 - Instrument not
    defined"). Returns None if the field or a matching option doesn't exist."""
    if not code:
        return None
    field = frappe.get_meta("Purchase Invoice").get_field("custom_payment_means_codes")
    if not field:
        return None

    code = str(code).strip()
    for option in (field.options or "").split("\n"):
        option = option.strip()
        if option == code or option.split(" - ", 1)[0].strip() == code:
            return option
    return None


@frappe.whitelist()
def get_fta_incoming_invoices():
    """Refresh received documents from Qvalia, then return the E-Invoice
    Incoming Invoice records still Not Submitted."""
    frappe.has_permission("Purchase Invoice", "create", throw=True)
    try:
        fetch_incoming_from_qvalia()
    except Exception:
        # Still show whatever was already captured if the live pull fails.
        frappe.log_error(frappe.get_traceback(), "Qvalia incoming: refresh on list")
    fta_invoices = frappe.db.get_all(
        'E-Invoice Incoming Invoice',
        filters={'status': 'Not Submitted'},
        fields=['name', 'document_id', 'incoming_invoice_file']
    )
    return fta_invoices


@frappe.whitelist()
def create_purchase_invoice_from_fta(docname: str):
    """
    Read the JSON file from E-Invoice Incoming Invoice doc
    and create a Purchase Invoice from it as Draft
    """
    frappe.has_permission("Purchase Invoice", "create", throw=True)
    try:
        # 1. Get the E-Invoice Incoming Invoice doc
        uae_doc = frappe.get_doc("E-Invoice Incoming Invoice", docname)

        if not uae_doc.incoming_invoice_file:
            frappe.throw(_("No invoice file attached to this record"))

        # 2. Get file doc and read content
        try:
            file_doc = frappe.get_doc("File", {
                "file_url": uae_doc.incoming_invoice_file
            })
            file_content = file_doc.get_content()
        except Exception as e:
            frappe.throw(_(f"Could not read file: {str(e)}"))

        if isinstance(file_content, bytes):
            file_content = file_content.decode("utf-8")

        # Stored content is the document object as JSON; older/other files may
        # be UBL XML. Pass whichever to the adapter, which parses both.
        try:
            invoice_json = json.loads(file_content)
        except (ValueError, TypeError):
            invoice_json = file_content

        # 3. Let the provider's adapter read its own JSON format. Use the
        # company that received the document (stored on capture); fall back to
        # the single enabled e-invoicing company, then the user's default.
        enabled = _enabled_qvalia_companies()
        company = (
            uae_doc.get("company")
            or (enabled[0] if len(enabled) == 1 else None)
            or frappe.defaults.get_user_default("Company")
            or frappe.db.get_single_value("Global Defaults", "default_company")
        )
        if not company:
            frappe.throw(_("Set a default Company for your user before importing incoming invoices."))
        parsed = _parse_with_adapter(company, invoice_json)

        supplier_name = parsed.get("supplier_name")
        vat_number = parsed.get("vat_number")
        # A received credit note must become a Purchase Invoice return (debit
        # note) with negative quantities, not a normal positive invoice.
        is_credit = bool(parsed.get("is_credit"))

        # Try to find supplier by VAT or name
        # supplier = None
        # if vat_number:
        #     supplier = frappe.db.get_value("Supplier", {"tax_id": vat_number}, "name")
        # if not supplier and supplier_name:
        #     supplier = frappe.db.get_value("Supplier", {"supplier_name": supplier_name}, "name")
        # if not supplier:
        #     frappe.throw(_(f"Supplier not found: {supplier_name} (VAT: {vat_number}). Please create the supplier first."))
                # Find supplier: VAT + name first, then VAT (only if unique), then name
        supplier = None
        if vat_number and supplier_name:
            supplier = frappe.db.get_value(
                "Supplier", {"tax_id": vat_number, "supplier_name": supplier_name}, "name"
            )
        if not supplier and vat_number:
            matches = frappe.get_all("Supplier", filters={"tax_id": vat_number}, pluck="name")
            if len(matches) == 1:
                supplier = matches[0]
            elif len(matches) > 1:
                frappe.throw(
                    _("More than one supplier has VAT {0}: {1}. The incoming invoice is from <b>{2}</b>. "
                      "Please make the supplier name match or correct the duplicate VAT numbers.").format(
                        vat_number, ", ".join(matches), supplier_name
                    ),
                    title=_("Duplicate Supplier VAT"),
                )
        if not supplier and supplier_name:
            supplier = frappe.db.get_value("Supplier", {"supplier_name": supplier_name}, "name")
        if not supplier:
            frappe.throw(_("Supplier not found: {0} (VAT: {1}). Please create the supplier first.").format(supplier_name, vat_number))
            
        # 4. Create Purchase Invoice
        pi = frappe.new_doc("Purchase Invoice")
        pi.company = company
        pi.supplier = supplier
        if is_credit:
            # Debit note / return: ERPNext requires is_return with negative
            # quantities; it then derives negative amounts and taxes.
            pi.is_return = 1
        pi.posting_date = parsed.get("posting_date")
        pi.due_date = parsed.get("due_date")
        pi.currency = parsed.get("currency") or "AED"
        # update_stock removed — avoids stock account/warehouse mismatch error

        # Set document identifier if custom field exists
        if frappe.db.exists("Custom Field", {"dt": "Purchase Invoice", "fieldname": "custom_document_id"}):
            # Same Document ID as the E-Invoice Incoming Invoice record, so
            # "Match & Approve" can find it again.
            pi.custom_document_id = uae_doc.document_id or parsed.get("document_id")

        # Exchange rate
        if parsed.get("conversion_rate"):
            pi.conversion_rate = parsed.get("conversion_rate")

        # 5. Account lookups for this company
        # Get default expense account (Cost of Goods Sold)
        expense_account = frappe.db.get_value(
            "Account",
            {
                "account_type": "Cost of Goods Sold",
                "company": company,
                "is_group": 0
            },
            "name"
        )

        # Fallback expense account if not found
        if not expense_account:
            expense_account = frappe.db.get_value(
                "Account",
                {
                    "account_name": "Cost of Goods Sold",
                    "company": company
                },
                "name"
            )

        # 6. Add invoice lines as items
        invoice_lines = parsed.get("lines") or []

        if not invoice_lines:
            frappe.throw(_("No invoice lines found in the JSON file"))

        for line in invoice_lines:
            item_name = line.get("name") or line.get("description")
            item_code = frappe.db.get_value("Item", {"item_name": item_name}, "name")

            if not item_code:
                item_code = frappe.db.get_value("Item", {"description": line.get("description")}, "name")

            if not item_code:
                frappe.throw(_(f"Item not found: {item_name}. Please create the item first."))

            qty = line.get("qty") or 1
            amount = line.get("amount") or 0
            if is_credit:
                # Return lines carry negative quantity (and amount); the rate
                # stays positive so ERPNext recomputes everything correctly.
                qty = -abs(qty)
                amount = -abs(amount)

            pi.append("items", {
                "item_code": item_code,
                "item_name": line.get("name"),
                "description": line.get("description"),
                "qty": qty,
                "uom": line.get("uom") or "Nos",
                "rate": line.get("rate") or 0,
                "amount": amount,
                "expense_account": expense_account,
            })

        # 7. Add taxes
        vat_rate = invoice_lines[0].get("vat_rate")
        if vat_rate is None:
            vat_rate = 5

        tax_account = frappe.db.get_value(
            "Account",
            {"account_name": "VAT 5%", "company": company},
            "name"
        )

        if tax_account and vat_rate > 0:
            pi.append("taxes", {
                "charge_type": "On Net Total",
                "account_head": tax_account,
                "rate": vat_rate,
                "description": f"VAT {vat_rate}%"
            })

        # 8. Payment means - the JSON gives a bare code ("1"), the field
        # needs the full option ("1 - Instrument not defined")
        pm_option = _payment_means_option(parsed.get("payment_means_code"))
        if pm_option:
            pi.custom_payment_means_codes = pm_option

        # 9. Insert as Draft only — never 
        if uae_doc.submit_response:
            try:
                response_data = json.loads(uae_doc.submit_response)
            except Exception:
                response_data = {}
            if not isinstance(response_data, dict):
                response_data = {}
            data = response_data.get("data") if isinstance(response_data.get("data"), dict) else {}

            reporting_status = data.get("reporting_status") or response_data.get("reporting_status")
            invoice_status = response_data.get("status") or data.get("status")
            if not isinstance(reporting_status, str):
                reporting_status = None
            if not isinstance(invoice_status, str):
                invoice_status = None
            if reporting_status:
                pi.custom_reporting_status = reporting_status.title()

            if invoice_status:
                pi.custom_einvoice_status = invoice_status.title()

    
        pi.flags.ignore_permissions = True
        pi.flags.ignore_mandatory = True
        pi.insert()

        # 10. Update Incoming Invoice status
        frappe.db.set_value("E-Invoice Incoming Invoice", docname, "status", "Submitted")
        frappe.db.commit()  # nosemgrep

        return {
            "purchase_invoice": pi.name,
            "message": f"Purchase Invoice {pi.name} created successfully as Draft"
        }
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "create_purchase_invoice_from_fta")
        return {
            "error": True,
            "message": str(e)
        }