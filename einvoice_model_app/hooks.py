app_name = "einvoice_model_app"
app_title = "MODEL E-INVOICE"
app_publisher = "Model Financial Consulting L.L.C"
app_description = "UAE e-invoicing (PINT-AE) for ERPNext through Qvalia — MODEL E-INVOICE"
app_email = "support@modelfc.ae"
app_license = "mit"
required_apps = ["erpnext"]

# NOTE: the e-invoicing engine in this app (core/, the PINT-AE UBL builder,
# the UAE country profile, the submit/status/webhook machinery) is derived
# from ERPGulf's MIT-licensed einvoice_erpgulf. See license.txt and README.md.
# This is a self-contained UAE build; it does not depend on einvoice_erpgulf.

# Tile on the /desk apps screen (Desktop Settings in "Apps" mode). Sites using the
# Desktop Icon grid get their icon from desktop_icon/ instead.
add_to_apps_screen = [
    {
        "name": app_name,
        "logo": "/assets/einvoice_model_app/images/ERPGulf.png",
        "title": "E-Invoice",
        "route": "/desk/e-invoice",
        "has_permission": "einvoice_model_app.permissions.check_app_permission",
    }
]

# =====================================================================
# COUNTRIES  (UAE only)
# =====================================================================
# The key is the country name exactly as on Company > Country; the value is
# the profile class holding the national rules (Peppol identifier scheme,
# tax-ID rule, tax categories, region codes, currency decimals, PINT
# customization IDs, UI labels).
einvoice_countries = {
    "United Arab Emirates": "einvoice_model_app.countries.ae.profile.AeProfile",
}


# =====================================================================
# PROVIDERS  (ASP / Peppol access point)
# =====================================================================
# The provider name exactly as it must appear in the E-Invoice Settings
# Provider dropdown -> the adapter class that talks to that provider's API.
# This is a Qvalia white-label build, so Qvalia is the only provider. The
# dropdown is extended automatically with this name on bench migrate.
einvoice_providers = {
    "AE": {
        "Qvalia": "einvoice_model_app.countries.ae.providers.qvalia.adapter.QvaliaAdapter",
    },
}


# =====================================================================
# Install / migrate
# =====================================================================
# core/setup.py installs the country fields for every country that has a
# Company and appends every registered provider name to the dropdowns.
after_install = "einvoice_model_app.core.setup.after_install"
after_migrate = "einvoice_model_app.core.setup.after_migrate"


# =====================================================================
# Client scripts
# =====================================================================
doctype_js = {
    "Sales Invoice": [
        "public/js/einvoice_common.js",
        "public/js/sales_invoice.js",
        "public/js/tooltip.js",
        "public/js/badge_sales.js",
    ],
    "Purchase Invoice": [
        "public/js/einvoice_common.js",
        "public/js/purchase.js",
        "public/js/tooltip_pos.js",
        "public/js/badges_purchase.js",
    ],
    "E-Invoice Settings": "public/js/e_invoice_settings.js",
    "Qvalia Partner Settings": "public/js/qvalia_partner_settings.js",
    "Company": ["public/js/company.js", "public/js/party_einvoice.js"],
    "Customer": "public/js/party_einvoice.js",
    "Supplier": "public/js/party_einvoice.js",
    "E-Invoice Incoming Invoice": "public/js/incoming_invoice.js",
}
doctype_list_js = {
    "Sales Invoice": "public/js/bulk_submit.js",
    "Purchase Invoice": "public/js/bulk_submit_pur.js",
    "E-Invoice Incoming Invoice": "public/js/incoming_invoice_list.js",
}


# =====================================================================
# Document events
# =====================================================================
doc_events = {
    "Sales Invoice": {
        "on_submit": "einvoice_model_app.core.submit_sales.generate_and_send_einvoice",
        "before_submit": "einvoice_model_app.core.validation.validate_accredited_service_provider",
        "before_cancel": "einvoice_model_app.core.validation.block_cancel_if_reported",
    },
    "Purchase Invoice": {
        "on_submit": "einvoice_model_app.core.send_purchase.generate_and_send_einvoice",
        "before_submit": "einvoice_model_app.core.validation.validate_accredited_service_provider",
        "before_cancel": "einvoice_model_app.core.validation.block_cancel_if_reported",
    },
    # One "E-Invoicing" tab per party: keep TRN/Tax ID and Peppol ID in step,
    # and create/update the one linked Address from the tab (core/party_fields.py).
    **{
        dt: {
            "validate": "einvoice_model_app.core.party_fields.validate_party",
            "on_update": "einvoice_model_app.core.party_fields.sync_party_links",
        }
        for dt in ("Customer", "Supplier")
    },
    # Company also carries the E-Invoice Config tab, synced to its backing
    # E-Invoice Settings row (core/einvoice_config.py).
    "Company": {
        "validate": "einvoice_model_app.core.party_fields.validate_party",
        "on_update": [
            "einvoice_model_app.core.party_fields.sync_party_links",
            "einvoice_model_app.core.einvoice_config.sync_company_config",
        ],
    },
}


# =====================================================================
# Fixtures: the shared custom fields (module "E-Invoice").
# =====================================================================
fixtures = [
    {"dt": "Custom Field", "filters": [["module", "=", "E-Invoice"]]},
]


# =====================================================================
# Scheduler
# =====================================================================
scheduler_events = {
    "cron": {
        "* * * * *": [
            "einvoice_model_app.core.webhook.update_webhook_logs",
        ],
        "*/5 * * * *": [
            "einvoice_model_app.core.status_sync.sync_pending_invoices",
        ],
        "*/15 * * * *": [
            "einvoice_model_app.core.incoming.sync_incoming_invoices",
        ],
    }
}

import einvoice_model_app.core.return_validation  # noqa: E402,F401
