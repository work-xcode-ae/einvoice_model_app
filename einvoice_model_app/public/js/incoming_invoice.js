// E-Invoice Incoming Invoice: fetch received documents from Qvalia and turn a
// captured one into a draft Purchase Invoice, without leaving this doctype.
frappe.ui.form.on('E-Invoice Incoming Invoice', {
    refresh: function (frm) {
        frm.clear_custom_buttons();

        // Pull the latest received documents from Qvalia.
        frm.add_custom_button(__('Fetch from Qvalia'), function () {
            frappe.call({
                method: 'einvoice_model_app.core.incoming.pull_incoming_invoices',
                freeze: true,
                freeze_message: __('Fetching incoming invoices from Qvalia...'),
                callback: function (r) {
                    const created = (r.message && r.message.created) || 0;
                    frappe.show_alert({
                        message: created
                            ? __('{0} new incoming invoice(s) captured.', [created])
                            : __('No new incoming invoices.'),
                        indicator: created ? 'green' : 'blue'
                    }, 6);
                }
            });
        });

        // Create a draft Purchase Invoice from this record.
        if ((frm.doc.status || '') !== 'Submitted' && !frm.is_new()) {
            frm.add_custom_button(__('Import to Purchase Invoice'), function () {
                frappe.call({
                    method: 'einvoice_model_app.core.incoming.create_purchase_invoice_from_fta',
                    args: { docname: frm.doc.name },
                    freeze: true,
                    freeze_message: __('Creating draft Purchase Invoice...'),
                    callback: function (r) {
                        const res = r.message || {};
                        if (res.error) {
                            frappe.msgprint({
                                title: __('Import Failed'),
                                message: frappe.utils.escape_html(res.message || 'Unknown error'),
                                indicator: 'red'
                            });
                        } else if (res.purchase_invoice) {
                            frappe.show_alert({
                                message: __('Created {0}', [res.purchase_invoice]),
                                indicator: 'green'
                            }, 6);
                            frappe.set_route('Form', 'Purchase Invoice', res.purchase_invoice);
                        }
                    }
                });
            }).toggleClass('btn-primary', true);
        }
    }
});
