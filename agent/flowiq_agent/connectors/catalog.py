"""What the owner sees for each connector in FlowIQ Agent > Connections: what it adds, which checks it feeds, how to get the
same data without connecting, and the two ways to sign in.

  flowiq : "Sign in with FlowIQ" - the seller approves FlowIQ's registered app on the platform's own page. The sign-in that
           comes back is kept on this PC; FlowIQ's server only signs each renewal with its app keys (nothing stored there).
  own    : "Use my own app" - the seller's own private app / self-access keys (or their own GSP account), entered here once.
           Nothing goes through FlowIQ's server at all.

The ids are the same in the engine (config/connectors.yaml) and the web app (lib/connectors).
"""
from __future__ import annotations

GSTIN_RE = r"^[0-3][0-9][A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"

CATALOG: dict[str, dict] = {
    "amazon": {
        "name": "Amazon Seller Central", "short": "Amazon", "kind": "oauth",
        "adds": ["Settlement reports", "All Orders report", "Tax report (MTR B2B / B2C)", "FBA customer returns", "FBA inventory ledger",
                 "FBA reimbursements", "Active listings"],
        "use_cases": ["UC9", "UC47", "UC48", "UC49", "UC50", "UC51", "UC52", "UC54"],
        "benefit": "Every order, settlement, fee, refund, TCS and FBA stock movement matched to the books.",
        "manual": "Seller Central > Reports: download the same reports into a folder added above.",
        "notes": ["The tax reports (MTR) need the Tax Invoicing role; without it the other reports are still fetched."],
        "own": {
            "title": "Use my own Amazon app (private developer)",
            "help": "Seller Central > Apps and Services > Develop Apps: register as a private developer, add an app with the roles "
                    "Finance and Accounting, Inventory and Order Tracking, Selling Partner Insights (and Tax Invoicing for MTR), then "
                    "click Authorize to get its refresh token. Copy the app's LWA client id and secret from View.",
            "fields": [{"key": "client_id", "label": "LWA client identifier", "secret": False},
                       {"key": "client_secret", "label": "LWA client secret", "secret": True},
                       {"key": "refresh_token", "label": "Refresh token (from Authorize)", "secret": True}],
        },
    },
    "flipkart": {
        "name": "Flipkart Seller Hub", "short": "Flipkart", "kind": "oauth",
        "adds": ["Orders and shipments", "Returns"],
        "use_cases": ["UC66"],
        "benefit": "Orders, returns and payouts matched to the books: missing sales, credit notes and short settlements found.",
        "manual": "Seller Hub > Reports: download the orders, returns and payments reports into a folder added above.",
        "notes": ["Flipkart's payouts are not offered through its API: add the Seller Hub payments report to a folder above."],
        "own": {
            "title": "Use my own Flipkart app (Self Access)",
            "help": "Seller API portal (api.flipkart.net) > Developer Admin: create a Self Access Application for your seller account "
                    "and copy its application id and secret.",
            "fields": [{"key": "app_id", "label": "Application id", "secret": False},
                       {"key": "app_secret", "label": "Application secret", "secret": True}],
        },
    },
    "gst_portal": {
        "name": "GST Portal (through a GST Suvidha Provider)", "short": "GST Portal", "kind": "otp",
        "adds": ["GSTR-2B (monthly)", "GSTR-1 summary", "GSTR-3B summary"],
        "use_cases": ["UC6", "UC38", "UC65"],
        "benefit": "Input credit checked bill by bill against GSTR-2B every month, and output tax against GSTR-1 / GSTR-3B.",
        "manual": "GST Portal > Returns dashboard: download GSTR-2B (JSON) each month into a folder added above.",
        "notes": ["Enable API access once on the GST Portal (Profile > Manage API Access). The session lasts as long as chosen there "
                  "(up to 30 days); then verify a new OTP here."],
        "own": {
            "title": "Use my own GSP account",
            "help": "If the company has its own account with a GST Suvidha Provider, enter the provider's API address and the "
                    "account's client id and secret. The provider must offer the standard taxpayer OTP / session / returns calls.",
            "fields": [{"key": "gsp_base_url", "label": "GSP API address (https://...)", "secret": False},
                       {"key": "client_id", "label": "GSP client id", "secret": False},
                       {"key": "client_secret", "label": "GSP client secret", "secret": True}],
        },
    },
    "zoho_crm": {
        "name": "Zoho CRM", "short": "Zoho CRM", "kind": "oauth",
        "adds": ["Deals and pipeline stages", "Accounts", "Deal owners"],
        "use_cases": ["UC67"],
        "benefit": "Sales pipeline, forecast and stuck or overdue deals on the dashboard, and deals won in CRM checked against the invoices in Tally.",
        "manual": "Zoho CRM > Deals and Accounts > export to CSV into a folder added above.",
        "notes": ["Read-only: FlowIQ never changes anything in Zoho CRM. Contacts (personal data) are not read."],
        "own": {
            "title": "Use my own Zoho app (Self Client)",
            "help": "In the Zoho API Console of your data centre (India: api-console.zoho.in) choose Self Client > Create. Copy the client ID "
                    "and secret, then under Generate Code enter the scope ZohoCRM.modules.deals.READ,ZohoCRM.modules.accounts.READ,"
                    "ZohoCRM.settings.fields.READ,ZohoCRM.users.READ,ZohoCRM.org.READ, a duration of 10 minutes and a description, and "
                    "copy the code it shows. Paste all three here within 10 minutes.",
            "fields": [{"key": "dc", "label": "Zoho data centre", "secret": False,
                        "options": [["in", "India (zoho.in)"], ["com", "United States (zoho.com)"], ["eu", "Europe (zoho.eu)"],
                                    ["com.au", "Australia (zoho.com.au)"], ["jp", "Japan (zoho.jp)"], ["ca", "Canada (zohocloud.ca)"],
                                    ["sa", "Saudi Arabia (zoho.sa)"], ["uk", "United Kingdom (zoho.uk)"]]},
                       {"key": "client_id", "label": "Client ID", "secret": False},
                       {"key": "client_secret", "label": "Client secret", "secret": True},
                       {"key": "code", "label": "Generated code (valid 10 minutes)", "secret": True}],
        },
    },
}


def public() -> dict:
    """The catalogue as the setup page shows it (no secrets in it to begin with)."""
    return CATALOG
