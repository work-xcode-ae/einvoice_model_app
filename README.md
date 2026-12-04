# MODEL E-INVOICE (`einvoice_model_app`)

A self-contained Frappe / ERPNext **v15–v16** app for **UAE e-invoicing**
(PINT-AE, FTA) through **Qvalia**, for Model Financial Consulting's
white-label partnership (MODEL E-INVOICE).

One app, no external e-invoicing dependency: it submits Sales and Purchase
Invoices as PINT-AE UBL, tracks their status, stores the returned XML/PDF,
receives webhooks and imports incoming supplier invoices.

## Origin and licence

The e-invoicing engine — the `core/` package, the PINT-AE UBL builder, the
UAE country profile and the submit/status/webhook machinery — is **derived
from [ERPGulf's `einvoice_erpgulf`](https://github.com/ERPGulf/einvoice_erpgulf)**,
used under the MIT License. It has been vendored in and trimmed to the UAE,
with the other countries and ASPs removed and Qvalia added as the provider,
so this app can be maintained independently. ERPGulf's copyright is retained
in `license.txt` as the MIT License requires. This app is itself MIT.

## How it fits together

- Model Financial Consulting is a Qvalia **white-label partner**. Each UAE
  company is a Qvalia **child account** under the partner account.
- Shared **partner credentials** live once in **Qvalia Partner Settings**.
- Each company's **E-Invoice Settings** sets `Provider = Qvalia` and holds
  that company's Qvalia **account registration number** (`accountRegNo`) in
  the **Client ID** field, and its Peppol ID in **Participant ID**.
- Every call goes under the partner prefix
  `/partner/{partnerRegNo}/transaction/{accountRegNo}/…`, so one partner API
  key serves every company.

## Install

```bash
cd frappe-bench
bench get-app https://github.com/work-xcode-ae/einvoice_model_app.git
bench --site <site> install-app einvoice_model_app
bench --site <site> migrate
bench build --app einvoice_model_app
```

No separate `einvoice_erpgulf` install — everything is in this app.

## Configure

1. **Qvalia Partner Settings** (single): *Partner Reg. No* (e.g. `AE1002665428`),
   *Base URL* (`https://api-test.qvalia.com` for sandbox), *Auth Mode*, and the
   *API Key* from the portal (Partner account → cogwheel → API & SFTP). Click
   **Test Connection**.
2. Per company, **E-Invoice Settings**: `Provider = Qvalia`, *Client ID* = the
   company's Qvalia accountRegNo, *Participant ID* = its Peppol ID. Click
   **Test Auth**. (The company's Qvalia account is created in the MODEL
   E-INVOICE portal; it must have API integration enabled and its Peppol ID
   registered for Invoice + CreditNote.)
3. On a Sales Invoice, submit — the PINT-AE UBL is built and sent to Qvalia.

## Status

| Phase | Scope | State |
| --- | --- | --- |
| 0 | App, Qvalia Partner Settings, auth, Test Auth | done |
| 1 | Send Sales Invoices (`POST …/invoices/outgoing`) | done |
| 2 | Status sync + signed webhook listener; XML/PDF download | done |
| 3 | Self-billed Purchase Invoices + credit notes | done |
| 4 | Incoming invoice import | done |
| 5 | PINT-AE 1.0.5 hardening; production cutover | planned |

Phases 0–4 are verified end-to-end on a live bench, including a full
two-way test between two companies: sales invoices and credit notes sent,
delivered over Peppol, captured on the receiver, and imported (invoices as
Purchase Invoices, credit notes as Purchase Invoice returns).

## Open items

- **TDD status** — reading the Tax Data Document status from the API and
  linking it to the invoice (pending a detail from Qvalia).
- **JWT token field** — the `/token` response shape needs confirming against
  Qvalia's Authentication API (`Auth Mode = API Key` avoids this).
- **Phase 5** — PINT-AE 1.0.5 hardening and the production cutover (production
  base URL, final validation tightening).
