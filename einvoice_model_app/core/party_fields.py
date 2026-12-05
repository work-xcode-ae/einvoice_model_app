"""One "E-Invoicing" tab on Company, Customer and Supplier.

Everything PINT-AE needs about a party is typed once, in that tab:

- Identity: TRN (kept in step with the standard Tax ID), Peppol ID
  (defaults to 0235:<first 10 digits of the TRN>), legal registration type /
  number / authority, FZ beneficiary ID (Customer, Supplier), B2C (Customer).
- Address & contact: address lines, city, Emirate, postal code, country,
  email, phone.

On save the app creates or updates ONE linked Address (``custom_einvoice_address``)
from the tab, marks it the primary address (Customer, Supplier) or the company
address (Company), and copies email + phone onto it. Invoices then pick that
address up by default, the submit check reads it, and the UBL builder reads it.

Fields are created here (not in fixtures/custom_field.json) because the tab
must sit after the doctype's last standard field, which differs by ERPNext
version; ``install_party_fields`` runs on every migrate.
"""

import frappe
from frappe import _

PARTY_DOCTYPES = ("Company", "Customer", "Supplier")
MODULE = "E-Invoice"
DEFAULT_COUNTRY = "United Arab Emirates"
EMIRATES = "\nAbu Dhabi\nAjman\nDubai\nFujairah\nRas Al Khaimah\nSharjah\nUmm Al Quwain"
LEGAL_TYPES = "Commercial/Trade license\nEmirates ID\nPassport\nCabinet Decision"

# Tab fields -> Address fields
ADDRESS_MAP = {
	"custom_einv_address_line1": "address_line1",
	"custom_einv_address_line2": "address_line2",
	"custom_einv_city": "city",
	"custom_einv_emirate": "emirate",
	"custom_einv_pincode": "pincode",
	"custom_einv_country": "country",
	"custom_einv_email": "email_id",
	"custom_einv_phone": "phone",
}

# Fields earlier versions of the app created elsewhere on these forms; they
# are kept (same fieldname, same data) and moved into the tab.
_TL = 'eval:doc.custom_legal_registration_identifier_type == "Commercial/Trade license"'


def _fields(doctype):
	f = [
		dict(fieldname="custom_einvoicing_tab", fieldtype="Tab Break", label="E-Invoicing"),
		dict(fieldname="custom_einv_identity_section", fieldtype="Section Break", label="E-Invoice Identity"),
		dict(
			fieldname="custom_einvoice_trn",
			fieldtype="Data",
			label="TRN",
			description="15-digit UAE Tax Registration Number. Kept in step with Tax ID.",
		),
		dict(
			fieldname="custom_peppol_id",
			fieldtype="Data",
			label="Peppol ID",
			description="Filled from the TRN as 0235:&lt;first 10 digits&gt; when left blank.",
		),
	]
	if doctype == "Customer":
		f.append(dict(fieldname="custom_is_b2c_customer", fieldtype="Check", label="Is B2C Customer"))
	f += [
		dict(fieldname="custom_einv_identity_cb", fieldtype="Column Break"),
		dict(
			fieldname="custom_legal_registration_identifier_type",
			fieldtype="Select",
			label="Legal Registration Identifier Type",
			options=LEGAL_TYPES,
		),
		dict(fieldname="custom_trade_license_number", fieldtype="Data", label="Legal Registration Number"),
		dict(
			fieldname="custom_legal_registration_authority",
			fieldtype="Data",
			label="Legal Registration Authority",
			depends_on=_TL,
			mandatory_depends_on=_TL if doctype == "Company" else None,
			description="e.g. Dubai Department of Economy and Tourism",
		),
	]
	if doctype in ("Customer", "Supplier"):
		f.append(dict(fieldname="custom_fz_beneficiary_id", fieldtype="Data", label="FZ Beneficiary ID"))
	f += [
		dict(fieldname="custom_einv_address_section", fieldtype="Section Break", label="E-Invoice Address & Contact"),
		dict(fieldname="custom_einv_address_line1", fieldtype="Data", label="Address Line 1"),
		dict(fieldname="custom_einv_address_line2", fieldtype="Data", label="Address Line 2"),
		dict(fieldname="custom_einv_city", fieldtype="Data", label="City"),
		dict(
			fieldname="custom_einv_emirate",
			fieldtype="Select",
			label="Emirate",
			options=EMIRATES,
			depends_on=f'eval:doc.custom_einv_country == "{DEFAULT_COUNTRY}"',
		),
		dict(fieldname="custom_einv_pincode", fieldtype="Data", label="Postal Code"),
		dict(
			fieldname="custom_einv_country",
			fieldtype="Link",
			label="Country",
			options="Country",
			default=DEFAULT_COUNTRY,
		),
		dict(fieldname="custom_einv_contact_cb", fieldtype="Column Break"),
		dict(fieldname="custom_einv_email", fieldtype="Data", label="Email", options="Email"),
		dict(fieldname="custom_einv_phone", fieldtype="Data", label="Phone", options="Phone"),
		dict(
			fieldname="custom_einvoice_address",
			fieldtype="Link",
			label="Linked Address",
			options="Address",
			read_only=1,
			no_copy=1,
			description="Created and kept up to date from the fields on this tab.",
		),
		dict(
			fieldname="custom_einvoice_contact",
			fieldtype="Link",
			label="Linked Contact",
			options="Contact",
			read_only=1,
			no_copy=1,
			depends_on="eval:!doc.custom_is_b2c_customer",
			description="Created from the email and phone on this tab.",
		),
	]
	return f


def _last_standard_field(doctype):
	"""Fieldname of the doctype's last standard (non-custom) field."""
	fields = frappe.get_all(
		"DocField",
		filters={"parent": doctype, "parenttype": "DocType"},
		fields=["fieldname"],
		order_by="idx desc",
		limit=1,
	)
	return fields[0].fieldname


def install_party_fields():
	"""Create / move the E-Invoicing tab fields. Safe to run on every migrate."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	spec = {}
	for doctype in PARTY_DOCTYPES:
		rows = _fields(doctype)
		prev = _last_standard_field(doctype)
		for row in rows:
			row["insert_after"] = prev
			row["module"] = MODULE
			row.setdefault("depends_on", None)
			row.setdefault("mandatory_depends_on", None)
			row.setdefault("description", None)
			prev = row["fieldname"]
		spec[doctype] = rows
	create_custom_fields(spec, update=True)
	for doctype in PARTY_DOCTYPES:
		frappe.clear_cache(doctype=doctype)


# ---------------------------------------------------------------- doc events
def _tin_peppol(trn):
	digits = "".join(c for c in (trn or "") if c.isdigit())
	return f"0235:{digits[:10]}" if len(digits) >= 10 else None


def validate_party(doc, method=None):
	"""Keep TRN and Tax ID in step, default the Peppol ID, mirror Company
	email / phone."""
	if not doc.meta.has_field("custom_einvoice_trn"):
		return
	trn = (doc.get("custom_einvoice_trn") or "").strip()
	tax = (doc.get("tax_id") or "").strip()
	if trn != tax:
		if not trn:
			trn = tax
		elif tax and not doc.is_new() and doc.has_value_changed("tax_id") and not doc.has_value_changed("custom_einvoice_trn"):
			trn = tax  # Tax ID edited in its standard place: the tab follows it.
	doc.custom_einvoice_trn = trn or None
	doc.tax_id = trn or None

	if not (doc.get("custom_peppol_id") or "").strip() and not doc.get("custom_is_b2c_customer"):
		peppol = _tin_peppol(doc.get("custom_einvoice_trn"))
		if peppol:
			doc.custom_peppol_id = peppol

	if not doc.get("custom_einv_country") and _has_address_values(doc):
		doc.custom_einv_country = DEFAULT_COUNTRY

	if doc.doctype == "Company":
		if doc.get("custom_einv_email"):
			doc.email = doc.custom_einv_email
		if doc.get("custom_einv_phone"):
			doc.phone_no = doc.custom_einv_phone


def _has_address_values(doc):
	return any(
		(doc.get(f) or "").strip()
		for f in ("custom_einv_address_line1", "custom_einv_city", "custom_einv_pincode")
	)


def sync_party_links(doc, method=None):
	"""on_update: create or update the one linked Address and Contact from
	the tab, and (Company) push the Peppol ID to E-Invoice Settings."""
	if not doc.meta.has_field("custom_einvoice_address") or getattr(doc.flags, "skip_einvoice_address_sync", False):
		return

	if doc.doctype == "Company":
		_sync_company_peppol(doc)

	_sync_party_address(doc)
	_sync_party_contact(doc)


def _sync_party_address(doc):
	if not (doc.get("custom_einv_address_line1") and doc.get("custom_einv_city")):
		return  # Address needs at least line 1 + city; nothing to sync yet.

	name = doc.get("custom_einvoice_address")
	if name and frappe.db.exists("Address", name):
		address = frappe.get_doc("Address", name)
	else:
		address = frappe.new_doc("Address")
		address.address_title = doc.name
		address.address_type = "Billing"

	changed = address.is_new()
	for src, dst in ADDRESS_MAP.items():
		if not address.meta.has_field(dst):
			continue
		value = doc.get(src) or ("" if dst != "country" else DEFAULT_COUNTRY)
		if (address.get(dst) or "") != value:
			address.set(dst, value)
			changed = True

	if doc.doctype == "Company":
		flags = {"is_your_company_address": 1, "is_primary_address": 1}
	else:
		flags = {"is_primary_address": 1}
	for key, value in flags.items():
		if not address.get(key):
			address.set(key, value)
			changed = True

	if not any(l.link_doctype == doc.doctype and l.link_name == doc.name for l in address.links):
		address.append("links", {"link_doctype": doc.doctype, "link_name": doc.name})
		changed = True

	if changed:
		address.flags.ignore_permissions = True
		address.save()

	if doc.get("custom_einvoice_address") != address.name:
		doc.db_set("custom_einvoice_address", address.name, update_modified=False)
	primary_field = {"Customer": "customer_primary_address", "Supplier": "supplier_primary_address"}.get(doc.doctype)
	if primary_field and doc.meta.has_field(primary_field) and doc.get(primary_field) != address.name:
		doc.db_set(primary_field, address.name, update_modified=False)
		if doc.meta.has_field("primary_address"):
			from frappe.contacts.doctype.address.address import get_address_display

			doc.db_set("primary_address", get_address_display(address.as_dict()), update_modified=False)


def _sync_party_contact(doc):
	"""Create / update one Contact from the tab's email and phone. A B2C
	customer (no Peppol ID) needs no contact. Companies have no primary-contact
	field, so the Contact is linked but not set as primary there."""
	email = (doc.get("custom_einv_email") or "").strip()
	phone = (doc.get("custom_einv_phone") or "").strip()
	if doc.get("custom_is_b2c_customer") or not (email or phone):
		return

	name = doc.get("custom_einvoice_contact")
	if name and frappe.db.exists("Contact", name):
		contact = frappe.get_doc("Contact", name)
	else:
		contact = frappe.new_doc("Contact")
		contact.first_name = doc.name

	changed = contact.is_new()

	def _set_primary(table, field, value):
		nonlocal changed
		if not value:
			return
		rows = contact.get(table)
		current = next((r for r in rows if r.get(field) == value), None)
		if current is None:
			contact.append(table, {field: value})
			current = contact.get(table)[-1]
			changed = True
		flag = {"email_ids": "is_primary", "phone_nos": "is_primary_phone"}[table]
		for r in rows:
			want = 1 if r is current else 0
			if r.get(flag) != want:
				r.set(flag, want)
				changed = True
		if table == "phone_nos" and not current.get("is_primary_mobile_no"):
			for r in rows:
				r.is_primary_mobile_no = 1 if r is current else 0
			changed = True

	_set_primary("email_ids", "email_id", email)
	_set_primary("phone_nos", "phone", phone)

	if not any(l.link_doctype == doc.doctype and l.link_name == doc.name for l in contact.links):
		contact.append("links", {"link_doctype": doc.doctype, "link_name": doc.name})
		changed = True

	if changed:
		contact.flags.ignore_permissions = True
		contact.save()

	if doc.get("custom_einvoice_contact") != contact.name:
		doc.db_set("custom_einvoice_contact", contact.name, update_modified=False)
	primary_field = {"Customer": "customer_primary_contact", "Supplier": "supplier_primary_contact"}.get(doc.doctype)
	if primary_field and doc.meta.has_field(primary_field) and not doc.get(primary_field):
		doc.db_set(primary_field, contact.name, update_modified=False)
		for disp, src in (("mobile_no", "phone_nos"), ("email_id", "email_ids")):
			if doc.meta.has_field(disp):
				doc.db_set(disp, phone if src == "phone_nos" else email, update_modified=False)


def _sync_company_peppol(doc):
	"""The Company's Peppol ID is the source; keep E-Invoice Settings rows in step."""
	peppol = (doc.get("custom_peppol_id") or "").strip()
	if not peppol or not frappe.db.table_exists("E-Invoice Settings"):
		return
	for row in frappe.get_all(
		"E-Invoice Settings", filters={"company": doc.name}, fields=["name", "participant_id"]
	):
		if row.participant_id != peppol:
			frappe.db.set_value("E-Invoice Settings", row.name, "participant_id", peppol, update_modified=False)


def get_einvoice_address(doctype, name):
	"""Name of the party's e-invoice Address, if it has one."""
	if not frappe.get_meta(doctype).has_field("custom_einvoice_address"):
		return None
	address = frappe.db.get_value(doctype, name, "custom_einvoice_address")
	return address if address and frappe.db.exists("Address", address) else None


# ---------------------------------------------------------------- backfill
def backfill_party_fields():
	"""Fill the tab from data already on the site. Never overwrites a value
	already in the tab. Used by the consolidate_einvoice_party_fields patch."""
	settings_peppol = {}
	if frappe.db.table_exists("E-Invoice Settings"):
		for row in frappe.get_all(
			"E-Invoice Settings",
			filters={"participant_id": ["is", "set"]},
			fields=["company", "participant_id", "use_for_submission"],
			order_by="use_for_submission asc, modified asc",
		):
			settings_peppol[row.company] = row.participant_id  # last wins: submission row, newest

	for doctype in PARTY_DOCTYPES:
		extra = {
			"Company": ["email", "phone_no"],
			"Customer": ["customer_primary_address", "customer_primary_contact", "email_id", "mobile_no"],
			"Supplier": ["supplier_primary_address", "supplier_primary_contact", "email_id", "mobile_no"],
		}[doctype]
		cols = ["name", "tax_id", "custom_einvoice_trn", "custom_peppol_id", "custom_einvoice_address", "custom_einvoice_contact", *ADDRESS_MAP]
		for d in frappe.get_all(doctype, fields=cols + extra):
			values = {}
			if not d.custom_einvoice_trn and d.tax_id:
				values["custom_einvoice_trn"] = d.tax_id.strip()
			if not d.custom_peppol_id:
				peppol = settings_peppol.get(d.name) if doctype == "Company" else None
				peppol = peppol or _tin_peppol(values.get("custom_einvoice_trn") or d.custom_einvoice_trn)
				if peppol and not (doctype == "Customer" and frappe.db.get_value(doctype, d.name, "custom_is_b2c_customer")):
					values["custom_peppol_id"] = peppol

			address_name = d.custom_einvoice_address or _current_address(doctype, d)
			if address_name:
				addr = frappe.db.get_value("Address", address_name, list(set(ADDRESS_MAP.values()) & _address_columns()), as_dict=True) or {}
				if not d.custom_einvoice_address:
					values["custom_einvoice_address"] = address_name
				for src, dst in ADDRESS_MAP.items():
					if not d.get(src) and addr.get(dst):
						values[src] = addr[dst]

			contact_name = d.custom_einvoice_contact or d.get("customer_primary_contact") or d.get("supplier_primary_contact")
			c_email = c_phone = None
			if contact_name and frappe.db.exists("Contact", contact_name):
				if not d.custom_einvoice_contact:
					values["custom_einvoice_contact"] = contact_name
				c_email = frappe.db.get_value("Contact Email", {"parent": contact_name, "is_primary": 1}, "email_id") or frappe.db.get_value("Contact Email", {"parent": contact_name}, "email_id")
				c_phone = frappe.db.get_value("Contact Phone", {"parent": contact_name, "is_primary_mobile_no": 1}, "phone") or frappe.db.get_value("Contact Phone", {"parent": contact_name}, "phone")

			email = d.get("email") or d.get("email_id") or c_email
			phone = d.get("phone_no") or d.get("mobile_no") or c_phone
			if not d.custom_einv_email and not values.get("custom_einv_email") and email:
				values["custom_einv_email"] = email
			if not d.custom_einv_phone and not values.get("custom_einv_phone") and phone:
				values["custom_einv_phone"] = phone

			if values:
				frappe.db.set_value(doctype, d.name, values, update_modified=False)


def _address_columns():
	return set(frappe.db.get_table_columns("Address"))


def _current_address(doctype, d):
	if doctype == "Customer" and d.get("customer_primary_address"):
		return d.customer_primary_address
	if doctype == "Supplier" and d.get("supplier_primary_address"):
		return d.supplier_primary_address
	filters = [
		["Dynamic Link", "link_doctype", "=", doctype],
		["Dynamic Link", "link_name", "=", d.name],
		["Address", "disabled", "=", 0],
	]
	order = "`tabAddress`.is_primary_address desc, `tabAddress`.modified desc"
	if doctype == "Company":
		order = "`tabAddress`.is_your_company_address desc, " + order
	rows = frappe.get_all("Address", filters=filters, fields=["name"], order_by=order, limit=1)
	return rows[0].name if rows else None
