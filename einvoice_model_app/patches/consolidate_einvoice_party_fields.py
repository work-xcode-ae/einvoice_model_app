"""Move every e-invoice party field into one "E-Invoicing" tab on Company,
Customer and Supplier, then fill the tab from data already on the site:
TRN from Tax ID, the Company's Peppol ID from E-Invoice Settings, and the
address / email / phone from the party's current primary address and contact.
Nothing already in the tab is overwritten."""

from einvoice_model_app.core.party_fields import backfill_party_fields, install_party_fields


def execute():
	install_party_fields()
	backfill_party_fields()
