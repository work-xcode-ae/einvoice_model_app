// E-invoicing for a company is configured on its E-Invoice Config tab
// (core/einvoice_config.py), backed by one E-Invoice Settings row.
frappe.ui.form.on("Company", {
	refresh(frm) {
		if (frm.is_new()) return;

		const show_json = (title, response) => {
			const pretty =
				typeof response === "string" ? response : JSON.stringify(response, null, 2);
			frappe.msgprint({
				title: __(title),
				message: `<pre style="white-space:pre-wrap;background:#f6f8fa;padding:12px;
					border-radius:6px;max-height:400px;overflow:auto;font-size:12px;">${frappe.utils.escape_html(
						pretty
					)}</pre>`,
				wide: true,
			});
		};

		frm.add_custom_button(
			__("Test Connection"),
			() => {
				frappe.call({
					method: "einvoice_model_app.core.verify_token.verify_auth",
					args: { company: frm.doc.name },
					freeze: true,
					freeze_message: __("Testing..."),
					callback: (r) => {
						show_json(__("Test Connection"), r.message);
						frm.reload_doc();
					},
				});
			},
			__("E-Invoicing")
		);

		frm.add_custom_button(
			__("Configure Webhook"),
			() => {
				frappe.call({
					method:
						"einvoice_model_app.countries.ae.providers.qvalia.webhook.configure_company_webhook",
					args: { company: frm.doc.name },
					freeze: true,
					freeze_message: __("Configuring webhook..."),
					callback: (r) => {
						show_json(__("Configure Webhook"), r.message && r.message.message);
						frm.reload_doc();
					},
				});
			},
			__("E-Invoicing")
		);
	},
});
