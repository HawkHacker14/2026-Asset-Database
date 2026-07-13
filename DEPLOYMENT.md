# Deployment Guide — Asset Inventory alongside Helpdesk

This deploys the Asset Inventory app onto the **same sandbox host that already runs Helpdesk**. The two apps run side by side as separate Windows services on separate ports, sharing the same domain controller for AD auth and the same SQL Server instance (but different databases).

| | Helpdesk (existing) | Asset Inventory (new) |
|---|---|---|
| Folder | `C:\Apps\helpdesk` | `C:\Apps\assetdb` |
| Port | 5000 | **5001** |
| Service name | (existing) | `AssetInventory` |
| Database | SQLite file | MSSQL `AssetInventory` |

> The app's `serve.py` listens on 5000 by default. **Step 5 changes it to 5001** so it doesn't collide with Helpdesk. Do not skip that.

---

## Prerequisites (one-time, on the sandbox host)

These may already be satisfied since Helpdesk runs here. Verify each.

1. **Python 3.8+** — `python --version`
2. **Microsoft ODBC Driver 18 for SQL Server** — this is the only new system dependency vs. Helpdesk. Check:
   ```powershell
   Get-OdbcDriver | Where-Object Name -like "*SQL Server*"
   ```
   If it's missing, download "ODBC Driver 18 for SQL Server" from Microsoft and install it. (If you only have Driver 17, set `DB_DRIVER` accordingly in `config.py`.)
3. **NSSM** — already present (Helpdesk uses it). You'll reuse the same `nssm.exe`.
4. **Network reachability** to the SQL box on 1433:
   ```powershell
   Test-NetConnection <SQL-SERVER> -Port 1433
   ```

---

## Step 1 — Create the database

On the SQL Server (SSMS or sqlcmd), create the empty database. The app creates its own tables on first run.

```sql
CREATE DATABASE AssetInventory;
```

If you use **SQL authentication**, also create the login now (see `DB_SETUP.md` for the exact grants). If you use **Windows authentication** (recommended), make sure the account that will run the service has a SQL login with `db_datareader`, `db_datawriter`, and (for first run) `db_ddladmin` on `AssetInventory`.

---

## Step 2 — Copy the app to the host

Copy the `assetdb` folder to `C:\Apps\assetdb` so you have:

```
C:\Apps\assetdb\
├── app.py
├── ad_auth.py
├── config.py
├── serve.py
├── requirements.txt
├── static\style.css
└── templates\*.html
```

---

## Step 3 — Create the virtual environment and install dependencies

```cmd
cd C:\Apps\assetdb
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

This installs Flask, Waitress, ldap3, **pyodbc**, and **openpyxl** (the last two are new vs. Helpdesk).

---

## Step 4 — Configure `config.py`

Open `C:\Apps\assetdb\config.py` and set:

**Database** (these match your SQL box):
```python
DB_SERVER   = 'SBX-SQL-01'          # or 'SBX-SQL-01\\INSTANCE'
DB_DATABASE = 'AssetInventory'
DB_AUTH     = 'windows'             # or 'sql' (then set creds via env vars in Step 6)
```

**Active Directory** — copy the exact same values you already use in Helpdesk's `config.py`:
```python
AD_SERVERS     = ['ldaps://sbx-DC-01.SBX.edu']
AD_DOMAIN      = 'sbx'
AD_DOMAIN_FQDN = 'sbx.edu'
AD_BASE_DN     = 'DC=sbx,DC=edu'
```

Leave `DB_TRUST_SERVER_CERT = 'yes'` for the sandbox (self-signed cert on the SQL box).

---

## Step 5 — Change the listening port to 5001

Edit `C:\Apps\assetdb\serve.py` and change the port so it doesn't collide with Helpdesk on 5000:

```python
serve(app, host='0.0.0.0', port=5001, threads=8)
```

(Also update the print line above it to say 5001 if you like — cosmetic.)

---

## Step 6 — Test it manually before installing the service

```cmd
cd C:\Apps\assetdb
venv\Scripts\activate
set SECRET_KEY=<paste-a-64-char-random-hex>
set BACKDOOR_PASSWORD=<a-strong-password>
python serve.py
```

You should see it start on port 5001. In a browser on the host, go to **http://localhost:5001**:
- Sign in as `localadmin` with the `BACKDOOR_PASSWORD` you set.
- Change the password via the **Password** link.
- Add one test asset, edit it, then check the **Audit** page shows both events.
- Click **CSV** and **Excel** on the dashboard to confirm exports download.

If that all works, stop it with `Ctrl+C` and proceed to install the service.

> Generate a SECRET_KEY with:
> ```cmd
> python -c "import secrets; print(secrets.token_hex(32))"
> ```

---

## Step 7 — Install as a Windows service with NSSM

Use the same `nssm.exe` you used for Helpdesk. From an **elevated** (Administrator) command prompt:

```cmd
cd C:\Apps\assetdb
C:\path\to\nssm.exe install AssetInventory
```

In the NSSM GUI that opens, set:

**Application tab**
- **Path:** `C:\Apps\assetdb\venv\Scripts\python.exe`
- **Startup directory:** `C:\Apps\assetdb`
- **Arguments:** `serve.py`

**Environment tab** — paste these (one per line), using your real values:
```
SECRET_KEY=<the-same-64-char-hex-from-step-6>
BACKDOOR_PASSWORD=<the-strong-password-from-step-6>
```
If you chose SQL auth in Step 4, also add:
```
DB_AUTH=sql
DB_USERNAME=assetdb_app
DB_PASSWORD=<sql-login-password>
```

**Details tab** (optional)
- **Display name:** `Asset Inventory`
- **Startup type:** Automatic

Click **Install service**.

> **If you use Windows authentication to SQL Server:** the service must run as a domain account that has the SQL grants from Step 1 — not "Local System." In the NSSM **Log on** tab, set the account to `SBX\svc-assetdb` (or whichever service account) and its password. With SQL auth you can leave it as Local System.

Then start it:
```cmd
nssm start AssetInventory
```

Check status:
```cmd
nssm status AssetInventory
```
It should report `SERVICE_RUNNING`.

---

## Step 8 — Open the firewall for port 5001

So other machines on the OT/sandbox subnet can reach it. Restrict the rule to your internal subnet, not "any":

```powershell
New-NetFirewallRule -DisplayName "Asset Inventory 5001" `
  -Direction Inbound -Protocol TCP -LocalPort 5001 `
  -RemoteAddress <your-subnet>/24 -Action Allow
```

(Mirror whatever scoping you used for Helpdesk's 5000 rule.)

---

## Step 9 — Verify the running service

From another machine on the subnet: **http://<sandbox-host-ip>:5001**

- Sign in with an **AD account** (your normal domain username/password). It should auto-provision as a `user`.
- Sign in as `localadmin`, go to **Users**, and promote your AD account to `admin` (or `agent`).
- Confirm the **Audit** page logged the role change.

---

## Post-deployment notes

**Backups.** Add `AssetInventory` to your SQL Server backup job. The audit log lives in that database, so it's covered by the same backup — but note a native SQL backup is required (not a file copy, unlike Helpdesk's SQLite file).

**Both services at once.** Helpdesk (5000) and Asset Inventory (5001) are fully independent — separate services, ports, and databases. Restarting one doesn't affect the other.

**Updating the app later.** Stop the service (`nssm stop AssetInventory`), replace the changed files, then start it again. Schema changes you make in SQL (e.g. a new asset column) need a matching edit to `app.py` and the templates — the app only auto-creates tables that don't yet exist; it doesn't migrate existing ones.

**Audit retention.** The Audit page shows the most recent 500 events; the table keeps everything. If it grows large over years, you can archive or prune old rows with a scheduled SQL job — e.g. delete `audit_log` rows older than 2 years.

## Quick service command reference

```cmd
nssm start AssetInventory
nssm stop AssetInventory
nssm restart AssetInventory
nssm status AssetInventory
nssm edit AssetInventory      :: reopen the config GUI
nssm remove AssetInventory    :: uninstall the service
```
