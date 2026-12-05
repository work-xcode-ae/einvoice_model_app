"""Low-level HTTP client for the Qvalia Partner API.

Partner-level, independent of any one company: it knows the base URL, the
partner registration number and how to authenticate. The per-company
``QvaliaAdapter`` wraps this client and adds the client account's
``accountRegNo`` to the path.

Qvalia hosts (white-label partners hit Qvalia's own API host):
    Sandbox      https://api-test.qvalia.com
    Production   https://api.qvalia.com

Auth (Qvalia Partner API):
    * API Key  — the key sent raw in the Authorization header (no "Bearer").
    * JWT      — POST /token/{partnerRegNo} with the API key, returns a token
                 valid ~1 hour, then sent as "Authorization: Bearer <token>".
Both are documented as equivalent; API Key is the default here because it
needs no extra round-trip.
"""

import frappe
import requests
from frappe import _

PARTNER_SETTINGS = "Qvalia Partner Settings"
TIMEOUT = 30
TOKEN_TTL_SEC = 55 * 60  # Qvalia JWT lives ~1 h; refresh a little early.


def get_partner_settings():
    """The single Qvalia Partner Settings doc (shared partner credentials)."""
    return frappe.get_single(PARTNER_SETTINGS)


def _extract_token(body):
    """Pull a JWT out of a /token response, tolerating a few field names."""
    if not isinstance(body, dict):
        return None
    for container in (body, body.get("data") if isinstance(body.get("data"), dict) else {}):
        for key in ("token", "jwt", "access_token", "accessToken", "accessTokenJwt", "id_token"):
            value = container.get(key)
            if value:
                return value
    return None


class QvaliaPartnerClient:
    def __init__(self, settings=None, account_api_key=None, account_reg_no=None):
        # ``settings`` is the Qvalia Partner Settings single doc (partner reg
        # no, base URL, auth mode, and the partner API key used as a fallback).
        #
        # ``account_api_key`` is one company's own Qvalia API key. When given,
        # it is used for authentication instead of the partner key, so a site
        # that only holds Company A's key can act for Company A alone. When it
        # is None, the partner key is used (the original single-key behaviour).
        # ``account_reg_no`` only scopes the JWT cache / token endpoint.
        self.settings = settings or get_partner_settings()
        self.account_api_key = (account_api_key or "").strip() or None
        self.account_reg_no = (account_reg_no or "").strip() or None

    # ---------------------------------------------------------- config
    @property
    def partner_reg_no(self):
        reg = (self.settings.partner_reg_no or "").strip()
        if not reg:
            frappe.throw(_("Set the Partner Reg. No on Qvalia Partner Settings."))
        return reg

    def base_url(self):
        url = (self.settings.base_url or "").strip()
        if not url:
            frappe.throw(_("Set the Base URL on Qvalia Partner Settings."))
        return url.rstrip("/")

    def _api_key(self):
        # A company's own key wins; otherwise fall back to the partner key.
        if self.account_api_key:
            return self.account_api_key
        key = self.settings.get_password("api_key", raise_exception=False)
        if not key:
            frappe.throw(
                _(
                    "No API key to authenticate with. Set this company's API Key on its "
                    "E-Invoice Config tab, or the partner API Key on Qvalia Partner Settings."
                )
            )
        return key

    @property
    def using_account_key(self):
        return bool(self.account_api_key)

    # ---------------------------------------------------------- auth
    def auth_headers(self, extra=None):
        # A per-company (account) key is accepted RAW in the Authorization
        # header on the bare Transaction API path (/transaction/{accountRegNo}/
        # ...) — confirmed against Qvalia. It is NOT valid on the partner-
        # prefixed proxy path, which is partner-scoped. The partner key follows
        # its configured mode (raw API key, or JWT via POST /token/{partnerRegNo}).
        mode = self.settings.auth_mode or "API Key"
        if not self.using_account_key and mode == "JWT":
            headers = {"Authorization": f"Bearer {self.get_valid_token()}"}
        else:
            headers = {"Authorization": self._api_key()}
        if extra:
            headers.update(extra)
        return headers

    def _token_cache_key(self):
        scope = self.account_reg_no or self.partner_reg_no
        return f"qvalia_token:{self.partner_reg_no}:{scope}"

    def get_valid_token(self):
        token = frappe.cache().get_value(self._token_cache_key())
        return token or self.fetch_token()

    def fetch_token(self):
        """Exchange the API key for a short-lived JWT via POST /token/{scope}.

        ``scope`` is the accountRegNo for a per-company key, else the partner
        reg no. The key is sent raw in the Authorization header for the
        exchange; the returned token is then used as ``Bearer <token>``.
        """
        scope = self.account_reg_no or self.partner_reg_no
        url = f"{self.base_url()}/token/{scope}"
        r = requests.post(url, headers={"Authorization": self._api_key()}, timeout=TIMEOUT)
        if r.status_code in (401, 403):
            frappe.throw(_("Qvalia rejected the key when exchanging it for a token (HTTP {0}).").format(r.status_code))
        r.raise_for_status()
        try:
            body = r.json() if r.content else {}
        except ValueError:
            body = {}
        token = _extract_token(body) or (r.text.strip() if r.text and not r.text.lstrip().startswith("{") else None)
        if not token:
            frappe.throw(_("Qvalia /token did not return a recognisable token: {0}").format(str(body)[:300]))
        frappe.cache().set_value(self._token_cache_key(), token, expires_in_sec=TOKEN_TTL_SEC)
        return token

    # ---------------------------------------------------------- requests
    def request(self, method, path, headers=None, timeout=None, **kwargs):
        """Authenticated request. ``path`` starts with "/"."""
        url = f"{self.base_url()}{path}"
        return requests.request(
            method,
            url,
            headers=self.auth_headers(headers),
            timeout=timeout or TIMEOUT,
            **kwargs,
        )

    # ---------------------------------------------------------- convenience
    def list_accounts(self, limit=1):
        return self.request("GET", f"/partner/{self.partner_reg_no}/account", params={"limit": limit})

    def get_account(self, account_reg_no):
        return self.request("GET", f"/partner/{self.partner_reg_no}/account/{account_reg_no}")

    # ---------------------------------------------------------- webhook (partner-level)
    def configure_webhook(self, url, types, include_child_accounts=None):
        """Register / replace the ONE partner webhook (full-set replace).

        ``include_child_accounts`` is the COMPLETE list of child accountRegNos
        to put on this subscription (max 500) — a list, not a boolean: an
        account left out is unsubscribed, [] unsubscribes all. One signing
        secret then verifies every child's deliveries. ``types`` is the full
        list of event types to receive each time."""
        body = {
            "url": url,
            "types": list(types),
            "includeChildAccounts": list(include_child_accounts or []),
        }
        return self.request(
            "PUT",
            f"/partner/{self.partner_reg_no}/webhook/configure",
            json=body,
            headers={"Content-Type": "application/json"},
        )

    def get_webhook(self):
        return self.request("GET", f"/partner/{self.partner_reg_no}/webhook")

    def webhook_secret(self):
        """The shared secret Qvalia signs webhook bodies with (X-Qvalia-Signature)."""
        return self.settings.get_password("webhook_secret", raise_exception=False)

    # ---------------------------------------------------------- webhook (per-account)
    def configure_account_webhook(self, account_reg_no, url, types):
        """Register / replace one child account's own webhook subscription.

        Scoped to a single account, so each company can have its own webhook
        URL and signing secret, independent of the partner webhook and of the
        other companies. The response's data.signingSecret is returned only on
        the creating call (read it back via account_webhook_secret otherwise)."""
        body = {"url": url, "types": list(types)}
        return self.request(
            "PUT",
            f"/partner/{self.partner_reg_no}/account/{account_reg_no}/webhook/configure",
            json=body,
            headers={"Content-Type": "application/json"},
        )

    def get_account_webhook(self, account_reg_no):
        return self.request(
            "GET", f"/partner/{self.partner_reg_no}/account/{account_reg_no}/webhook"
        )

    def rotate_account_webhook_secret(self, account_reg_no, webhook_id):
        return self.request(
            "POST",
            f"/partner/{self.partner_reg_no}/account/{account_reg_no}/webhook/{webhook_id}/secret",
        )

    def get_account_webhook_event(self, account_reg_no, event_id):
        """Refetch a single missed delivery (Qvalia keeps events ~30 days)."""
        return self.request(
            "GET",
            f"/partner/{self.partner_reg_no}/account/{account_reg_no}/webhook/{event_id}",
        )
