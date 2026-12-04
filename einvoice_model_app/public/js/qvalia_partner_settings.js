frappe.ui.form.on("Qvalia Partner Settings", {
    refresh(frm) {
        frm.add_custom_button(__("Test Connection"), () => {
            frappe.call({
                method:
                    "einvoice_model_app.e_invoice.doctype.qvalia_partner_settings.qvalia_partner_settings.test_connection",
                freeze: true,
                freeze_message: __("Testing connection to Qvalia…"),
                callback: (r) => {
                    const res = r.message || {};
                    frappe.msgprint({
                        title: res.status === "success" ? __("Success") : __("Failed"),
                        message: res.message || __("No response."),
                        indicator: res.status === "success" ? "green" : "red",
                    });
                    frm.reload_doc();
                },
            });
        });

        frm.add_custom_button(__("Configure Webhook"), () => {
            frappe.call({
                method:
                    "einvoice_model_app.countries.ae.providers.qvalia.webhook.configure_webhook",
                freeze: true,
                freeze_message: __("Registering webhook with Qvalia…"),
                callback: (r) => {
                    const res = r.message || {};
                    frappe.msgprint({
                        title: res.status === "success" ? __("Success") : __("Failed"),
                        message: res.message || __("No response."),
                        indicator: res.status === "success" ? "green" : "red",
                    });
                    frm.reload_doc();
                },
            });
        });
    },
});
