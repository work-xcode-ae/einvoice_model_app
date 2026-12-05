"""E-Invoice Config tab on Company.

Everything needed to CONNECT a company to Qvalia is entered on one tab of the
Company form, so there is no separate screen to hunt for:

- Enabled / Use for submission
- Account Reg. No (the Qvalia accountRegNo, a.k.a. Client ID)
- API Key — this company's own Qvalia key. Leave it blank to fall back to the
  partner key in Qvalia Partner Settings. A key here lets a site act for this
  company alone, and revoking it in the portal only affects this company.
- Base URL override (optional)
- Allow credit note without the original invoice
- Webhook URL / ID / Secret (filled automatically by Configure Webhook)
- Last connection-test status / response

The tab is the editing surface. Behind it the app keeps one **E-Invoice
Settings** row per company (provider = Qvalia), created and updated from the
tab, so all the existing send / status / webhook code keeps reading that row
unchanged. Credentials flow tab -> row; webhook + test results flow row -> tab.
"""

import frappe

from einvoice_model_app.core.party_fields import MODULE, _last_standard_field

PROVIDER = "Qvalia"
SETTINGS_DOCTYPE = "E-Invoice Settings"

# Company (Config tab) field  ->  E-Invoice Settings field. Credentials and
# options only; these flow tab -> row.
CONFIG_MAP = {
	"custom_einvoice_enabled": "enabled",
	"custom_einvoice_use_for_submission": "use_for_submission",
	"custom_qvalia_account_reg_no": "client_id",
	"custom_einvoice_base_url_override": "base_url_override",
	"custom_allow_cn_without_original": "allow_credit_note_without_original",
}
# Password fields handled separately (need get_password / encrypted save).
PASSWORD_MAP = {"custom_qvalia_api_key": "api_key"}
# Written back row -> tab (filled by Configure Webhook / Test Connection).
READBACK_MAP = {
	"custom_einvoice_webhook_url": "webhook_url",
	"custom_einvoice_webhook_uuid": "webhook_uuid",
	"custom_einvoice_last_test_status": "last_test_status",
	"custom_einvoice_last_test_on": "last_test_on",
	"custom_einvoice_last_test_response": "last_test_response",
}
READBACK_PASSWORD_MAP = {"custom_einvoice_webhook_secret": "webhook_secret"}


def _fields():
	return [
		dict(fieldname="custom_einvoice_config_tab", fieldtype="Tab Break", label="E-Invoice Config"),
		dict(fieldname="custom_cfg_connection_section", fieldtype="Section Break", label="Connection"),
		dict(fieldname="custom_einvoice_enabled", fieldtype="Check", label="Enabled"),
		dict(
			fieldname="custom_einvoice_use_for_submission",
			fieldtype="Check",
			label="Use for Submission",
			default="1",
			depends_on="eval:doc.custom_einvoice_enabled",
			description="Send this company's invoices to Qvalia on submit.",
		),
		dict(fieldname="custom_cfg_connection_cb", fieldtype="Column Break"),
		dict(
			fieldname="custom_allow_cn_without_original",
			fieldtype="Check",
			label="Allow Credit Note without Original Invoice",
		),
		dict(fieldname="custom_cfg_creds_section", fieldtype="Section Break", label="Qvalia Credentials"),
		dict(
			fieldname="custom_qvalia_account_reg_no",
			fieldtype="Data",
			label="Account Reg. No (Client ID)",
			description="This company's Qvalia accountRegNo, e.g. AE100200200200.",
		),
		dict(
			fieldname="custom_qvalia_api_key",
			fieldtype="Password",
			label="API Key",
			description="This company's own Qvalia key. Leave blank to use the partner key in Qvalia Partner Settings.",
		),
		dict(fieldname="custom_cfg_creds_cb", fieldtype="Column Break"),
		dict(
			fieldname="custom_einvoice_base_url_override",
			fieldtype="Data",
			label="Base URL Override",
			description="Optional. Defaults to the Base URL on Qvalia Partner Settings.",
		),
		dict(
			fieldname="custom_cfg_webhook_section",
			fieldtype="Section Break",
			label="Webhook",
			description=(
				"For near-instant incoming documents. Register this company's webhook in the "
				"MODEL portal (Companies &gt; this company &gt; Webhooks): set the Endpoint URL below, "
				"tick the event types and Create signing key, Save, then paste the signing key Qvalia "
				"shows into Webhook Secret here and save. Optional — without it, incoming documents are "
				"still polled every 15 minutes."
			),
		),
		dict(
			fieldname="custom_einvoice_webhook_url",
			fieldtype="Data",
			label="Endpoint URL (paste into the portal)",
			read_only=1,
			no_copy=1,
			description="Copy this into the portal's webhook Endpoint URL for this company.",
		),
		dict(fieldname="custom_einvoice_webhook_uuid", fieldtype="Data", label="Webhook ID", read_only=1, no_copy=1),
		dict(fieldname="custom_cfg_webhook_cb", fieldtype="Column Break"),
		dict(
			fieldname="custom_einvoice_webhook_secret",
			fieldtype="Password",
			label="Webhook Secret",
			no_copy=1,
			description="Paste the signing key the portal shows after you save the webhook.",
		),
		dict(fieldname="custom_cfg_diag_section", fieldtype="Section Break", label="Diagnostics", collapsible=1),
		dict(fieldname="custom_einvoice_last_test_status", fieldtype="Data", label="Last Test Status", read_only=1, no_copy=1),
		dict(fieldname="custom_einvoice_last_test_on", fieldtype="Datetime", label="Last Test On", read_only=1, no_copy=1),
		dict(fieldname="custom_cfg_diag_cb", fieldtype="Column Break"),
		dict(
			fieldname="custom_einvoice_last_test_response",
			fieldtype="Small Text",
			label="Last Test Response",
			read_only=1,
			no_copy=1,
		),
	]


def install_config_fields():
	"""Create the E-Invoice Config tab on Company. Safe on every migrate."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	rows = _fields()
	prev = _last_standard_field("Company")
	for row in rows:
		row["insert_after"] = prev
		row["module"] = MODULE
		for key in ("depends_on", "description", "default", "read_only", "no_copy", "collapsible"):
			row.setdefault(key, None)
		prev = row["fieldname"]
	create_custom_fields({"Company": rows}, update=True)
	frappe.clear_cache(doctype="Company")


# ---------------------------------------------------------------- sync
def _backing_row_name(company):
	return frappe.db.get_value(SETTINGS_DOCTYPE, {"company": company, "provider": PROVIDER}, "name")


def get_backing_row(company, create=False):
	"""The E-Invoice Settings row that backs a company's Config tab."""
	name = _backing_row_name(company)
	if name:
		return frappe.get_doc(SETTINGS_DOCTYPE, name)
	if not create:
		return None
	row = frappe.new_doc(SETTINGS_DOCTYPE)
	row.company = company
	row.provider = PROVIDER
	row.provider_name = f"Qvalia - {company}"
	return row


def sync_company_config(doc, method=None):
	"""on_update(Company): push the Config tab down to the backing E-Invoice
	Settings row, then read the webhook / test fields back up."""
	if not doc.meta.has_field("custom_einvoice_config_tab") or not frappe.db.table_exists(SETTINGS_DOCTYPE):
		return
	if getattr(doc.flags, "skip_einvoice_config_sync", False):
		return

	account = (doc.get("custom_qvalia_account_reg_no") or "").strip()
	api_key = _get_company_password(doc, "custom_qvalia_api_key")
	enabled = doc.get("custom_einvoice_enabled")

	row = get_backing_row(doc.name, create=bool(account or api_key or enabled))
	if row is None:
		return

	changed = row.is_new()
	_checks = ("enabled", "use_for_submission", "allow_credit_note_without_original")
	for src, dst in CONFIG_MAP.items():
		value = doc.get(src)
		if dst in _checks:
			differs = int(row.get(dst) or 0) != int(value or 0)
			value = int(value or 0)
		else:
			differs = (row.get(dst) or "") != (value or "")
		if differs:
			row.set(dst, value)
			changed = True

	# Peppol ID (participant_id) is owned by the identity tab.
	peppol = (doc.get("custom_peppol_id") or "").strip()
	if peppol and row.get("participant_id") != peppol:
		row.participant_id = peppol
		changed = True

	# Password: compare decrypted, set plaintext so Frappe re-encrypts on save.
	if row.get("name") and not row.is_new():
		current_key = row.get_password("api_key", raise_exception=False) or ""
	else:
		current_key = ""
	if (api_key or "") != current_key:
		row.api_key = api_key or None
		changed = True

	# Webhook signing secret: when entered on the tab (e.g. pasted from the
	# MODEL portal's per-company webhook), push it down to the row so the
	# receiver can verify this company's deliveries.
	webhook_secret = _get_company_password(doc, "custom_einvoice_webhook_secret")
	if webhook_secret:
		if row.get("name") and not row.is_new():
			current_secret = row.get_password("webhook_secret", raise_exception=False) or ""
		else:
			current_secret = ""
		if webhook_secret != current_secret:
			row.webhook_secret = webhook_secret
			changed = True

	# Show the endpoint URL to paste into the portal once the company is set up.
	if account or api_key or enabled:
		from einvoice_model_app.countries.ae.providers.qvalia.webhook import listener_url

		url = listener_url()
		if (row.get("webhook_url") or "") != url:
			row.webhook_url = url
			changed = True

	if row.get("auth_type") is None and row.meta.has_field("auth_type"):
		row.auth_type = "api_key"

	if changed:
		row.flags.ignore_permissions = True
		row.save()

	_read_back(doc, row)


def _read_back(doc, row):
	"""Copy the webhook + last-test fields row -> tab (read-only on the tab)."""
	updates = {}
	for dst, src in READBACK_MAP.items():
		value = row.get(src)
		if (doc.get(dst) or "") != (value or ""):
			updates[dst] = value
	for key, value in updates.items():
		doc.db_set(key, value, update_modified=False)

	secret = row.get_password("webhook_secret", raise_exception=False)
	if secret and doc.get("custom_einvoice_webhook_secret") != secret:
		doc.db_set("custom_einvoice_webhook_secret", secret, update_modified=False)


def _get_company_password(doc, fieldname):
	"""Decrypted value of a Password field on a possibly-unsaved Company doc."""
	value = doc.get(fieldname)
	if value and not str(value).startswith("*"):
		return value  # user just typed a new value (plaintext in the form)
	if doc.get("name"):
		try:
			return doc.get_password(fieldname, raise_exception=False)
		except Exception:
			return None
	return None


# ---------------------------------------------------------------- backfill
def backfill_company_config():
	"""Fill each Company's Config tab from its existing E-Invoice Settings row.
	Never overwrites a value already on the tab."""
	if not frappe.db.table_exists(SETTINGS_DOCTYPE):
		return
	rows = frappe.get_all(
		SETTINGS_DOCTYPE,
		filters={"provider": PROVIDER},
		fields=["name", "company", "client_id", "enabled", "use_for_submission",
				"base_url_override", "allow_credit_note_without_original",
				"webhook_url", "webhook_uuid", "last_test_status", "last_test_on", "last_test_response"],
		order_by="use_for_submission desc, modified desc",
	)
	seen = set()
	for r in rows:
		if not r.company or r.company in seen or not frappe.db.exists("Company", r.company):
			continue
		seen.add(r.company)
		values = {}
		tab = frappe.db.get_value(
			"Company", r.company,
			["custom_qvalia_account_reg_no", "custom_einvoice_enabled",
			 "custom_einvoice_use_for_submission", "custom_einvoice_base_url_override",
			 "custom_allow_cn_without_original", "custom_einvoice_webhook_url", "custom_einvoice_webhook_uuid"],
			as_dict=True,
		) or {}
		pairs = {
			"custom_qvalia_account_reg_no": r.client_id,
			"custom_einvoice_enabled": r.enabled,
			"custom_einvoice_use_for_submission": r.use_for_submission,
			"custom_einvoice_base_url_override": r.base_url_override,
			"custom_allow_cn_without_original": r.allow_credit_note_without_original,
			"custom_einvoice_webhook_url": r.webhook_url,
			"custom_einvoice_webhook_uuid": r.webhook_uuid,
			"custom_einvoice_last_test_status": r.last_test_status,
			"custom_einvoice_last_test_on": r.last_test_on,
			"custom_einvoice_last_test_response": r.last_test_response,
		}
		for field, value in pairs.items():
			if value in (None, "") or tab.get(field) not in (None, "", 0):
				continue
			values[field] = value
		if values:
			frappe.db.set_value("Company", r.company, values, update_modified=False)

		# Passwords: copy only when the tab has none yet.
		doc = frappe.get_doc(SETTINGS_DOCTYPE, r.name)
		for tab_field, row_field in (("custom_qvalia_api_key", "api_key"), ("custom_einvoice_webhook_secret", "webhook_secret")):
			if frappe.db.get_value("Company", r.company, tab_field):
				continue
			secret = doc.get_password(row_field, raise_exception=False)
			if secret:
				company = frappe.get_doc("Company", r.company)
				company.set(tab_field, secret)
				company.flags.skip_einvoice_config_sync = True
				company.flags.skip_einvoice_address_sync = True
				company.flags.ignore_permissions = True
				company.save()
