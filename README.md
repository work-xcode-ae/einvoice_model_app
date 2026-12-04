# MODEL E-INVOICE (`einvoice_model_app`)

A Frappe / ERPNext **v15–v16** app that adds **Qvalia** as a UAE e-invoicing
provider, on top of [`einvoice_erpgulf`](https://github.com/ERPGulf/einvoice_erpgulf).

It is a thin provider adapter: the shared engine (submit on invoice submit,
status sync, XML/PDF attachments, webhook logging, incoming-invoice import,
the cancel block and the **PINT-AE UBL** builder) all live in
`einvoice_erpgulf`. This app only registers the `Qvalia` provider and talks to
the Qvalia Partner API under your white-label partner account.

## How it fits together

- You are a **Qvalia white-label partner** (MODEL E-INVOICE). Each UAE company
  is a Qvalia **child account** under your partner account.
- Shared **partner credentials** are stored once in **Qvalia Partner Settings**.
- Each company's **E-Invoice Settings** picks `Provider = Qvalia` and holds that
  company's Qvalia **account registration number** (`accountRegNo`) in the
  **Client ID** field.
- Every API call goes under the partner prefix
  `/partner/{partnerRegNo}/transaction/{accountRegNo}/…`, so one partner API
  key serves every company.

## Install

```bash
cd frappe-bench
bench get-app https://github.com/ERPGulf/einvoice_erpgulf.git
bench get-app https://github.com/work-xcode-ae/einvoice_model_app.git
bench --site <site> install-app einvoice_erpgulf
bench --site <site> install-app einvoice_model_app
bench --site <site> migrate
bench build --app einvoice_model_app
```

## Configure

1. **Qvalia Partner Settings** (single): set *Partner Reg. No* (e.g.
   `AE1002665428`), *Base URL* (`https://api-test.qvalia.com` for sandbox),
   *Auth Mode* and the *API Key* from the portal (Partner account → cogwheel →
   API & SFTP). Click **Test Connection**.
2. Per company, **E-Invoice Settings**: `Provider = Qvalia`, *Client ID* = the
   company's Qvalia account registration number, *Participant ID* = its Peppol
   ID. Click **Test Auth**.

The company's Qvalia account is created in the MODEL E-INVOICE portal; make
sure it has **API integration enabled** and its **Peppol ID registered**
(Invoice + CreditNote) or the API cannot reach it.

## Status

This is **phase 0**: app skeleton, Qvalia Partner Settings, authentication and
the connection/auth checks. Still to come:

| Phase | Scope |
| --- | --- |
| 1 | Send Sales Invoices (build PINT-AE UBL → `POST …/invoices/outgoing`) |
| 2 | Status sync (poll) + signed webhook listener; XML/PDF download |
| 3 | Credit notes + self-billed Purchase Invoices |
| 4 | Incoming invoice import |
| 5 | PINT-AE 1.0.5 validation hardening; production cutover |

See `integration-plan.md` for the full plan.

## Open items

- **TDD status** — how to read the Tax Data Document status from the API and
  link it to the invoice (asked Qvalia; pending).
- **Sandbox host** — confirm `api-test.qvalia.com` for the test key.
- **JWT token field** — the `/token` response shape needs confirming against
  the Qvalia Authentication API spec (`Auth Mode = API Key` avoids this).

## Licence

MIT. Not affiliated with ERPGulf; `einvoice_erpgulf` is a separate MIT project.
