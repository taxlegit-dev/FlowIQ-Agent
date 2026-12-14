# Third-party connectors (Amazon, Flipkart, GST Portal, Zoho CRM)

FlowIQ reads Tally first. A marketplace or a government portal is suggested only when the company's own books show it would
complete an analysis, and the owner connects it when they choose. Nothing has to be connected up front.

Connections live in the **FlowIQ agent on the client's PC**, next to the Tally connection: they are made on the agent's setup
page (step 4, *Marketplaces and government portals*), the sign-in is kept there encrypted, and the platform's data is fetched
there and stays there. The FlowIQ server stores no sign-in and no platform data; the web app shows each connection's status.

## How it works

```
 Agent (client PC)                                                    Engine                          Web app
 ─────────────────                                                    ──────                          ───────
 (1) Tally sync + run ─────────────── encrypted bundle ──────────────► connector_suggest.py ─ counts ─► banner + Connections
                                                                       (config/connectors.yaml)          (status view)
 (2) suggestions.json (with figures) comes back to the PC ◄──────────── results
 (3) setup page > Connections: "suggested - 4,937 entries in Tally involve Amazon…"
     owner connects:  Sign in with FlowIQ  |  Use my own app  |  GST OTP
 (4) sign-in kept in agent.secure (AES-GCM, key protected by Windows DPAPI for that Windows user)
 (5) fetch on the PC (each Tally run, or Fetch now) -> <agent home>/connectors/<company>/<id>/ + labels (.flowiq_types.json)
 (6) folder copied into the evidence like any folder source -> engine files it where the use cases read (no AI reading)
 (7) status only (no sign-in, no data) ─────────────────────────────────────────────────────────────► connections table
```

1. **Suggest** - after the evidence step the engine runs `scripts/connector_suggest.py`. For each connector in
   `engine/legacy/config/connectors.yaml` it measures the company's Tally data against the connector's `signals`:
   - Amazon / Flipkart: party / ledger names, how many vouchers, sales and receipts.
   - GST Portal: input-GST entries in the last 3 months and the months with no GSTR-2B.

   Strength: `recommended` (the books show the platform is used and none of its data is on file), `optional` (the data already
   comes in through a folder), or not listed (already connected, or no sign of the platform).
   The full reasons, with figures, come back to the PC in `companies/<id>/connectors/suggestions.json` and are shown on the
   agent's setup page. The run summary carries counts only, which the web app stores in `connection_suggestions` for its banner.
2. **Connect** (agent setup page, `flowiq_agent/setup_ui.py`; logic in `flowiq_agent/connectors/auth.py`). Two ways, the
   owner picks per platform:

   | | Sign in with FlowIQ | Use my own app |
   |---|---|---|
   | Amazon | Seller Central consent page for FlowIQ's public SP-API app | The company's private SP-API app: LWA client id + secret + refresh token (from *Authorize*) |
   | Flipkart | Flipkart's consent page for FlowIQ's app | The seller's Self Access application: app id + secret (client-credentials) |
   | GST Portal | GSTIN + portal user name → OTP, through FlowIQ's GSP account | Same OTP, through the company's own GSP account (API address, client id + secret) |
   | Zoho CRM | Zoho's consent page for FlowIQ's server-based client (read-only scopes, offline access) | The company's own Self Client: data centre + client id + secret + a generated code (10 minutes), swapped for a refresh token on the PC |
   | FlowIQ server's part | Signs with FlowIQ's app / GSP keys and hands the answer straight back. Stores nothing. | None - the agent talks to the platform directly |

   "Sign in with FlowIQ" (OAuth): the agent asks `/api/agent/connectors/oauth/<id>/start` → the browser on the PC opens the
   platform's consent page → the platform returns to `/api/connectors/<id>/callback` → the server swaps the code for the sign-in
   and holds it sealed in `connector_signins` for at most 10 minutes → the agent collects it once with
   `/api/agent/connectors/oauth/<id>/pickup` (the row is deleted as it is handed over). Each run the agent renews an access token
   with `/api/agent/connectors/oauth/<id>/token`, sending the sign-in it keeps; a rotated sign-in comes back and replaces it on the PC.

   GST through FlowIQ's GSP: `/api/agent/connectors/gst/otp` and `/gst/session` (the session goes to the agent), then
   `/gst/return` per return and month with that session. Nothing is stored or logged on the server.
3. **Fetch** - in each run that reads Tally, and with *Fetch now* on the setup page (which then asks FlowIQ to read the new
   files), the agent runs `flowiq_agent/connectors/<id>.py` for each connected account. One connector failing never fails the
   run; a refused sign-in marks the connection *sign-in expired* (connect again). It writes `state/connections.json` (read by the
   suggestions) and reports the status to `/api/agent/connectors/status`.
4. **Use** - `sources.mirror` copies each connector folder with each file's label (`hint_type`, `hint_period`).
   `evidence_intake.scan` accepts labelled files with method `connector` (no AI sample) and places them:
   - `marketplace_reports` → `evidence/amazon/` (UC9, UC47-UC54)
   - `flipkart_reports` → `evidence/flipkart/` (UC66)
   - `gstr2b` → `evidence/gstr2b/<YYYY-MM>/` (UC6)
   - `gstr1_summary` / `gstr3b_summary` → extracted registers (UC38, UC65)

## Data and security

- **On the PC:** sign-ins in `agent.secure` (key bound to the Windows user by DPAPI; useless if copied), fetched files under
  `<agent home>/connectors/<company>/`, the fetch cursor beside them. The setup page never shows a stored secret; the fields
  for keys are password fields; the page is loopback-only with a session token and Host / Origin checks.
- **On the server:** the connection status (`connections`: status, own app or FlowIQ, account label such as the seller id or
  GSTIN, last fetch, file count, plain error) and the suggestion counts (`connection_suggestions`). A sign-in passes through
  only while FlowIQ's keys are needed (OAuth code swap, token renewal, GSP call) and is never written to the database or logs,
  except the sealed hand-over row (`connector_signins`, 10 minutes, deleted when collected).
- **Disconnect** (setup page) deletes the sign-in from the PC and stops fetching; files already fetched stay on the PC. The owner
  withdraws the permission on the platform too (Seller Central > Manage Your Apps; Flipkart; GST Portal > Manage API Access).
- In the web app a **checker** can *Fetch now* (a run with a Tally read) and *Not now*; an **owner** can *Switch on* the checks a
  connector feeds. Connecting happens only on the PC.
- No buyer-identifying (restricted) Amazon report is requested.

## Setting up "Sign in with FlowIQ" (once, for the FlowIQ server)

| Connector | What to register | Server settings (`web/.env`) |
|---|---|---|
| Amazon | A **public** SP-API app (Solution Provider Portal), roles: Selling partner insights, Finance and accounting, Amazon fulfilment, Inventory and order tracking, Tax invoicing (for MTR). Redirect URI `https://<app>/api/connectors/amazon/callback`. | `AMAZON_SPAPI_APP_ID`, `AMAZON_LWA_CLIENT_ID`, `AMAZON_LWA_CLIENT_SECRET`, `AMAZON_SPAPI_REGION=eu` (India), `AMAZON_SPAPI_DRAFT=true` until published |
| Flipkart | A third-party application in Flipkart's Seller APIs portal, redirect URL `https://<app>/api/connectors/flipkart/callback`. | `FLIPKART_CLIENT_ID`, `FLIPKART_CLIENT_SECRET` (`FLIPKART_API_BASE` for the sandbox) |
| Zoho CRM | A **server-based client** in the Zoho API Console (api-console.zoho.com), *Multi-DC* switched on, redirect URI `https://<app>/api/connectors/zoho_crm/callback`. | `ZOHO_CLIENT_ID`, `ZOHO_CLIENT_SECRET` |
| GST Portal | An account with a GST Suvidha Provider. Each taxpayer enables *API access* on the GST Portal (Profile > Manage API Access). | `GSP_PROVIDER`, `GSP_BASE_URL`, `GSP_CLIENT_ID`, `GSP_CLIENT_SECRET` |

Until these are set, *Sign in with FlowIQ* answers "not set up on this FlowIQ server yet - use your own app"; *Use my own app*
works without anything on the server (the agent need not even be paired to connect, only to run).

**GSP adapter.** `generic` (OTP, session, returns by kind and period as simple JSON) is implemented twice: for FlowIQ's GSP in
`web/src/lib/connectors/gst.ts` (`PATHS`) and for a company's own GSP in `agent/flowiq_agent/connectors/gsp.py` (`PATHS`).
Once a GSP is chosen, add its paths / request shape in both.

**Flipkart payouts.** Flipkart's public Seller APIs give orders and returns, not settlements. UC66 reconciles payouts from the Seller
Hub payments report placed in a folder, and says so until it is there.

**Zoho CRM (UC67).** Read-only scopes: `ZohoCRM.modules.deals.READ, ZohoCRM.modules.accounts.READ, ZohoCRM.settings.fields.READ,
ZohoCRM.users.READ, ZohoCRM.org.READ`; Contacts are not read. The sign-in names the organisation's data centre; the API address
(`api_domain`) is kept with the connection and only `https://www.zohoapis.<tld>` addresses are called. One Zoho organisation per
company: a sign-in to another organisation is refused at the next fetch. Each run asks only for what changed since the last
(`If-Modified-Since`, plus Zoho's deleted-deals list) and rewrites `deals.csv`, `accounts.csv`, `stages.csv`, `users.csv` and
`stage_log.csv` (when each deal entered its stage, as FlowIQ saw it) - type `crm_records`, placed in `evidence/crm/`. A GSTIN
field on Accounts is found by its name or label. UC67 matches each CRM account to a Tally customer by GSTIN, else by name, and
writes `reports/sales_pipeline.json`, shown on the company's *Sales pipeline* page. Amounts in another currency are converted
with the deal's exchange rate (home-currency units per unit of the deal currency); check this against the client's CRM
currency settings. Zoho's own exports (Deals / Accounts CSV) in a folder work the same, without stage ageing.

## Adding a connector

1. **Engine** - a block in `engine/legacy/config/connectors.yaml`: `produces`, `use_cases`, `signals`, `benefit`, `adds`, `manual`.
2. **Agent** - `connectors/<id>.py` (`Connector` subclass: `ID`, `LABEL`, `fetch(ctx)`, files written with `base.write` /
   `write_csv` and an evidence type), registered in `connectors/__init__.py`; its entry in `connectors/catalog.py` (what the
   setup page shows, the own-app fields); its token logic in `connectors/auth.py`.
3. **Web** - `web/src/lib/connectors/<id>.ts`: `ConnectorDef` + adapter (used for *Sign in with FlowIQ* and the status view),
   added to `CONNECTORS`, settings in `lib/env.ts`.
4. **Tests** - `web/tests/connectors.test.ts` checks the ids and checks match across engine, agent and web;
   `agent/tests/test_connectors.py` covers fetch, sign-in storage and both sign-in ways; `engine/tests/test_connectors.py` the
   suggestions and use cases.

## Before going live

`npm run db:migrate` (tables `connections`, `connection_suggestions`, `connector_signins`), deploy web + engine, update the agent
on each PC. Test with each platform's sandbox (Amazon SP-API sandbox, Flipkart sandbox, the GSP's test GSTIN, a Zoho CRM developer
edition or trial org) before a client account.
