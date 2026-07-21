# Deployment Guide — Asset Inventory on IIS (HttpPlatformHandler)

This deploys the Asset Inventory app under **IIS using HttpPlatformHandler**, where IIS launches and supervises the Python/Waitress process itself. No NSSM. IIS terminates HTTPS with your domain-issued certificate and forwards plain HTTP to Waitress on a loopback port it chooses.

```
Browser ──HTTPS──> IIS (443, your domain cert) ──HTTP──> Waitress on 127.0.0.1:<random>
                     │                                      (launched + supervised by IIS)
                     └─ HttpPlatformHandler picks the port, passes it via %HTTP_PLATFORM_PORT%
```

This runs alongside the existing Helpdesk service without conflict — Helpdesk keeps its own port/service; this app is an IIS site on 443 (or a chosen host header).

---

## Prerequisites

1. **IIS installed** with these role services: *Web Server*, *Application Development*, and *WebSocket* is not required. Confirm IIS serves a test page first.
2. **HttpPlatformHandler module** — this is NOT part of IIS by default. Download "HttpPlatformHandler v1.2" from Microsoft (IIS.NET) and install the MSI on the host. After install, you'll see `httpPlatformHandler` available as a handler.
3. **Python 3.8+** installed system-wide (so IIS can reach `python.exe` in the venv).
4. **Microsoft ODBC Driver 18 for SQL Server** (same as the NSSM path):
   ```powershell
   Get-OdbcDriver | Where-Object Name -like "*SQL Server*"
   ```
5. **Your domain-issued certificate** available in the host's certificate store (see Step 6).

---

## Step 1 — Copy the app and create the venv

Copy the `assetdb` folder to `C:\Apps\assetdb`, then:

```cmd
cd C:\Apps\assetdb
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

Create the log folder HttpPlatformHandler writes to:
```cmd
mkdir C:\Apps\assetdb\logs
```

---

## Step 2 — Create the database

On SQL Server:
```sql
CREATE DATABASE AssetInventory;
```
Grant the **IIS Application Pool identity** access (see Step 5 for which identity). Details and the exact grants are in `DB_SETUP.md`.

---

## Step 3 — Configure `config.py`

Set your SQL Server and AD values (copy AD settings verbatim from Helpdesk's config):

```python
DB_SERVER   = 'SBX-SQL-01'
DB_DATABASE = 'AssetInventory'
DB_AUTH     = 'windows'        # uses the app pool identity; or 'sql' with env-var creds

AD_SERVERS     = ['ldaps://sbx-DC-01.SBX.edu']
AD_DOMAIN      = 'sbx'
AD_DOMAIN_FQDN = 'sbx.edu'
AD_BASE_DN     = 'DC=sbx,DC=edu'
```

You do **not** set the port here — IIS supplies it. `serve.py` already reads `HTTP_PLATFORM_PORT` and binds 127.0.0.1 automatically.

---

## Step 4 — Edit `web.config`

A ready `web.config` ships in the folder. Open `C:\Apps\assetdb\web.config` and replace the two placeholder secrets:

```xml
<environmentVariable name="SECRET_KEY" value="REPLACE-WITH-64-CHAR-HEX" />
<environmentVariable name="BACKDOOR_PASSWORD" value="REPLACE-WITH-STRONG-PASSWORD" />
<environmentVariable name="BEHIND_PROXY" value="true" />
```

Generate the SECRET_KEY:
```cmd
python -c "import secrets; print(secrets.token_hex(32))"
```

`BEHIND_PROXY=true` is important — it turns on the ProxyFix middleware and secure cookies so the app generates correct `https://` URLs behind IIS.

> **Note on secrets in web.config:** they sit in plaintext readable by anyone with file access to the folder. Restrict NTFS permissions on `C:\Apps\assetdb` to Administrators + the app pool identity. For stricter handling, IIS supports encrypting the `appSettings`/config section with `aspnet_regiis -pe`, or you can set these as machine-level environment variables instead and remove them from web.config.

---

## Step 5 — Create the IIS site and application pool

In **IIS Manager**:

1. **Create an app pool**: Application Pools → Add Application Pool.
   - Name: `AssetInventoryPool`
   - .NET CLR version: **No Managed Code** (Python isn't .NET; this avoids loading the CLR).
   - Identity: under Advanced Settings → Process Model → Identity. For **Windows auth to SQL**, set this to a domain service account (`SBX\svc-assetdb`) that has the SQL grants. For **SQL auth**, the default `ApplicationPoolIdentity` is fine.

2. **Create the site**: Sites → Add Website.
   - Site name: `AssetInventory`
   - Application pool: `AssetInventoryPool`
   - Physical path: `C:\Apps\assetdb`
   - Binding: choose **https**, port **443**, and set the **Host name** (e.g. `assets.sbx.edu`) so it coexists with anything else on 443. Select your domain certificate (Step 6).

If you'd rather run it on a subpath of an existing site instead of its own hostname, you can add it as an Application under a site — but a dedicated host header is cleaner and avoids URL-prefix issues.

---

## Step 6 — Bind the domain-issued certificate

Since you have an internal-CA (domain-issued) cert:

1. Make sure the cert (with private key) is imported into **Local Computer → Personal** store on the host. If you requested it via the AD Certificate Services web enrollment or `certreq`, it's already there.
2. In the site's **https binding**, pick that certificate from the SSL certificate dropdown. Match the binding **host name** to the cert's subject/SAN (e.g. `assets.sbx.edu`).
3. Because it's issued by your domain CA, every domain-joined client already trusts it — no browser warnings. Non-domain machines would need the CA root, but on the sandbox that's typically not a concern.

Create a DNS A record for the host name (`assets.sbx.edu` → host IP) so clients can resolve it.

---

## Step 7 — Permissions on the app folder

The app pool identity needs to read the app and write logs:

```powershell
# Read/execute on the app
icacls "C:\Apps\assetdb" /grant "IIS AppPool\AssetInventoryPool:(OI)(CI)RX"
# Write on the logs folder
icacls "C:\Apps\assetdb\logs" /grant "IIS AppPool\AssetInventoryPool:(OI)(CI)M"
```

If the pool runs as a domain service account instead, grant that account the same rights in place of `IIS AppPool\AssetInventoryPool`.

---

## Step 8 — Start and verify

1. In IIS Manager, **Start** the site (it starts the app pool too). The first request triggers HttpPlatformHandler to launch `python.exe serve.py`.
2. Browse to **https://assets.sbx.edu** from a domain-joined machine.
3. Sign in as `localadmin` with the `BACKDOOR_PASSWORD` from web.config; change the password via the **Password** link.
4. Add a test asset, edit it, and confirm the **Audit** page logs both events.
5. Confirm the padlock shows a valid (domain-trusted) certificate.

If the page 502s or won't start, check `C:\Apps\assetdb\logs\stdout*.log` — HttpPlatformHandler writes the Python process output there, so startup errors (bad ODBC driver, SQL connection, config typo) show up at the bottom.

---

## How the process lifecycle works now (vs. NSSM)

- **Start/stop:** controlled by the IIS site + app pool. Stopping the site stops the Python process. Recycling the app pool restarts it.
- **Crash recovery:** HttpPlatformHandler relaunches the process on the next request (per `startupRetryCount`).
- **Idle shutdown:** by default IIS app pools idle-timeout after 20 minutes of no requests, which would stop the Python process until the next hit (causing a slow first request). For an always-on internal tool, set the app pool's **Idle Time-out** to `0` and **Start Mode** to `AlwaysRunning` (Advanced Settings), optionally with Application Initialization to warm it on boot.
- **Auto-start on boot:** with app pool Start Mode = AlwaysRunning and the site set to start automatically, IIS brings it up when the server boots — no separate service registration.

---

## Updating the app later

```
1. Stop the IIS site (or recycle the app pool).
2. Replace the changed files in C:\Apps\assetdb.
3. Start the site. The next request relaunches Python with the new code.
```

A small trick: HttpPlatformHandler watches for changes to `web.config`. Touching/saving `web.config` forces a clean process restart without an IIS click — handy after editing environment variables.

---

## Recommended app pool settings (summary)

| Setting | Value | Why |
|---|---|---|
| .NET CLR version | No Managed Code | Python isn't .NET |
| Identity | domain svc account (Windows-auth SQL) or ApplicationPoolIdentity (SQL auth) | DB access |
| Idle Time-out (minutes) | 0 | keep the OT tool always responsive |
| Start Mode | AlwaysRunning | survive reboots, no cold first request |

---

## Quick checklist

- [ ] HttpPlatformHandler MSI installed
- [ ] venv created, `pip install -r requirements.txt` done
- [ ] `logs\` folder created
- [ ] `AssetInventory` database created + app pool identity granted access
- [ ] `config.py` set (SQL + AD)
- [ ] `web.config` secrets replaced; `BEHIND_PROXY=true`
- [ ] App pool: No Managed Code, correct identity, Idle Time-out 0, AlwaysRunning
- [ ] Site bound to https:443 with domain cert + host header
- [ ] DNS record for the host name
- [ ] NTFS permissions granted (read app, write logs)
- [ ] Verified login, audit, export, and valid padlock over HTTPS
