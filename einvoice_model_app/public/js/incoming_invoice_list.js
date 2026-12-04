// E-Invoice Incoming Invoice list: pull received documents from Qvalia on demand.
frappe.listview_settings['E-Invoice Incoming Invoice'] = {
    onload: function (listview) {
        listview.page.add_inner_button(__('Fetch from Qvalia'), function () {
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
                    listview.refresh();
                }
            });
        });
    }
};
