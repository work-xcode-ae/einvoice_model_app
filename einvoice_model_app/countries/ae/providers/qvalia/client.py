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


class QvaliaPartnerClient:
    def __init__(self, settings=None):
        # ``settings`` is the Qvalia Partner Settings single doc.
        self.settings = settings or get_partner_settings()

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
        key = self.settings.get_password("api_key", raise_exception=False)
        if not key:
            frappe.throw(_("Set the API Key on Qvalia Partner Settings."))
        return key

    # ---------------------------------------------------------- auth
    def auth_headers(self, extra=None):
        mode = self.settings.auth_mode or "API Key"
        if mode == "JWT":
            headers = {"Authorization": f"Bearer {self.get_valid_token()}"}
        else:
            headers = {"Authorization": self._api_key()}
        if extra:
            headers.update(extra)
        return headers

    def _token_cache_key(self):
        return f"qvalia_token:{self.partner_reg_no}"

    def get_valid_token(self):
        token = frappe.cache().get_value(self._token_cache_key())
        return token or self.fetch_token()

    def fetch_token(self):
        """Exchange the API key for a JWT via POST /token/{partnerRegNo}.

        The token field name in the response still needs to be confirmed
        against the Qvalia Authentication API spec; a few likely shapes are
        accepted below. Only used when auth_mode is "JWT".
        """
        url = f"{self.base_url()}/token/{self.partner_reg_no}"
        r = requests.post(url, headers={"Authorization": self._api_key()}, timeout=TIMEOUT)
        r.raise_for_status()
        body = r.json() if r.content else {}
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        token = body.get("token") or body.get("jwt") or data.get("token") or data.get("jwt")
        if not token:
            frappe.throw(_("Qvalia /token did not return a token: {0}").format(str(body)[:300]))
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
