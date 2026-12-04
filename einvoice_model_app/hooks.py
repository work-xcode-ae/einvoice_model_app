app_name = "einvoice_model_app"
app_title = "MODEL E-INVOICE"
app_publisher = "Model Financial Consulting L.L.C"
app_description = "Qvalia-backed UAE e-invoicing provider for ERPNext, built on top of einvoice_erpgulf"
app_email = "support@modelfc.ae"
app_license = "mit"

# This app only adds a provider; the shared engine (submit, status sync,
# attachments, webhooks, incoming import, the cancel block, the UAE PINT-AE
# UBL builder) lives in einvoice_erpgulf and must be installed.
required_apps = ["einvoice_erpgulf"]


# =====================================================================
# PROVIDER REGISTRATION
# =====================================================================
# einvoice_erpgulf's registry merges the `einvoice_providers` hook across
# every installed app (frappe.get_hooks). By contributing this dict we add
# "Qvalia" to the UAE provider list without forking einvoice_erpgulf.
#
# After `bench migrate`, einvoice_erpgulf's sync_provider_options() appends
# "Qvalia" to the Provider dropdown on E-Invoice Settings automatically.
#
# Per company, the Qvalia *account registration number* (accountRegNo) is
# read from E-Invoice Settings.client_id; the shared partner credentials are
# held once in the Qvalia Partner Settings single doctype.
einvoice_providers = {
    "AE": {
        "Qvalia": "einvoice_model_app.countries.ae.providers.qvalia.adapter.QvaliaAdapter",
    },
}


# =====================================================================
# Client scripts
# =====================================================================
doctype_js = {
    "Qvalia Partner Settings": "public/js/qvalia_partner_settings.js",
}
