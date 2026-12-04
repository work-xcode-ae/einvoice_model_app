"""Remove the Oman-only custom fields left over from the ERPGulf fork.

The app is UAE-only now, but earlier installs created Oman custom fields on
Sales Invoice, Purchase Invoice, Item Tax Template, Address and Supplier.
Fixture sync only inserts/updates, so it never drops them; this patch deletes
them from existing sites. Dropping a Custom Field also removes its column.
"""

import frappe

# (doctype, fieldname) pairs to delete
OMAN_FIELDS = [
	("Sales Invoice", "custom_om_transaction_type_code"),
	("Sales Invoice", "custom_om_credit_note_reason_code"),
	("Sales Invoice", "custom_om_vat_exemption_reason_code"),
	("Sales Invoice", "custom_om_zero_rating_reason_code"),
	("Sales Invoice", "custom_company_country"),
	("Purchase Invoice", "custom_om_transaction_type_code"),
	("Purchase Invoice", "custom_om_credit_note_reason_code"),
	("Purchase Invoice", "custom_om_vat_exemption_reason_code"),
	("Purchase Invoice", "custom_om_zero_rating_reason_code"),
	("Item Tax Template", "custom_om_vat_exemption_reason_code"),
	("Item Tax Template", "custom_om_zero_rating_reason_code"),
	("Address", "custom_om_special_zone"),
	("Address", "custom_governorate"),
	("Supplier", "custom_marmin_profile_id"),
]


def execute():
	for doctype, fieldname in OMAN_FIELDS:
		name = frappe.db.get_value(
			"Custom Field", {"dt": doctype, "fieldname": fieldname}, "name"
		)
		if name:
			frappe.delete_doc("Custom Field", name, force=True, ignore_permissions=True)
	frappe.db.commit()
