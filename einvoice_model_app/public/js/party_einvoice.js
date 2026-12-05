// E-Invoicing tab on Company / Customer / Supplier (fields: core/party_fields.py).
// Suggest the Peppol ID from the TRN as soon as it is typed; the server does
// the same on save, and keeps TRN and Tax ID in step.
(() => {
	const suggest_peppol = (frm) => {
		const digits = (frm.doc.custom_einvoice_trn || "").replace(/\D/g, "");
		if (digits.length >= 10 && !frm.doc.custom_peppol_id && !frm.doc.custom_is_b2c_customer) {
			frm.set_value("custom_peppol_id", `0235:${digits.slice(0, 10)}`);
		}
	};
	const handlers = {
		custom_einvoice_trn(frm) {
			suggest_peppol(frm);
			if (frm.doc.custom_einvoice_trn && frm.doc.tax_id !== frm.doc.custom_einvoice_trn) {
				frm.set_value("tax_id", frm.doc.custom_einvoice_trn);
			}
		},
		tax_id(frm) {
			if (frm.doc.tax_id && frm.doc.custom_einvoice_trn !== frm.doc.tax_id) {
				frm.set_value("custom_einvoice_trn", frm.doc.tax_id);
			}
		},
	};
	["Company", "Customer", "Supplier"].forEach((dt) => frappe.ui.form.on(dt, handlers));
})();
