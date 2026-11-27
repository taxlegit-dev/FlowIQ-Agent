# TallyPrime connection (agent)

Both modes use one connector: `agent/flowiq_agent/tally.py` builds a `TallyEndpoint`, and every fetch runs the existing,
read-only `scripts/tally_connector.py` / `tally_mirror.py` with `TALLY_HOST` and `TALLY_PORT` set from it (the existing
connector already reads those two variables, so the current automation is unchanged).

| Mode | When | What the user enters | Detection |
| --- | --- | --- | --- |
| **Local** | TallyPrime runs on the same PC (or the agent is installed on the Tally server) | Nothing (port only if not 9000) | `localhost:9000`, then `127.0.0.1:9000` |
| **Server** | TallyPrime runs on another machine on the LAN / VPN | IP address or hostname, port (default 9000) | As entered |

## Checks, in order (`probe()`)

1. **Configuration**: hostname / IPv4 / IPv6 only (no `http://`, path, user or spaces); port 1-65535; local mode accepts only `localhost` / `127.0.0.1`.
2. **Name resolution**: failure → `dns`.
3. **Public address guard** (server mode): Tally's XML port has no encryption or password, so a public internet address is refused unless the user explicitly accepts the risk → `public_address`. Recommended instead: VPN, or the agent on the Tally server in local mode.
4. **TCP connect** (4 s): `refused`, `timeout`, `unreachable`.
5. **Tally XML/HTTP service**: `GET /` must answer like TallyPrime ("TallyPrime Server is Running") → else `not_tally` / `timeout`.
6. **Companies**: the existing connector's company collection export (read-only). None open → `no_company`; Tally error text → `tally_error` with the connector's own fix.

Each failure carries a plain-language fix (`FIXES` in `tally.py`). The user selects companies from the list Tally returns;
only those are saved and synced. The connection is stored in the agent's encrypted settings (DPAPI-protected key, bound to
the Windows user); the web app only receives mode, host, port and status for display.

## Command line (support)

```
python -m flowiq_agent detect                 # local mode
python -m flowiq_agent test --host 192.168.1.20 --port 9000
```
