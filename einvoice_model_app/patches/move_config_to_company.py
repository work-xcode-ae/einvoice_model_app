"""Add the E-Invoice Config tab on Company and fill it from each company's
existing E-Invoice Settings row, so connection settings live on the Company
form. The E-Invoice Settings row stays as the backing store the send / status /
webhook code reads; the Company tab is now the editing surface."""

from einvoice_model_app.core.einvoice_config import backfill_company_config, install_config_fields


def execute():
	install_config_fields()
	backfill_company_config()
