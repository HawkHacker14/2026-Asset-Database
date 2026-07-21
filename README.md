# OT Asset Inventory (with Active Directory + SQL Server)

A locally hosted asset inventory app for an offline industrial (OT) network. Tracks network-connected assets — PLCs, HMIs, RTUs, switches, sensors, servers — with their IP, MAC, VLAN, location, ownership, status, and criticality. Users sign in with their domain credentials via LDAP; a single local backdoor admin account is preserved for emergencies (AD outage, initial setup).

Built on the same Flask + AD + role model as the helpdesk app, with a **Microsoft SQL Server** backend instead of SQLite.

## Features

- **AD authentication** via LDAP/LDAPS bind — no agents to install
- **Auto-provisioning** — AD users appear the first time they sign in
- **Local backdoor admin** — always works, never touches AD
- **Three roles**: `user` (read-only view), `agent` (add/edit assets), `admin` (manages everything + users)
- **Network-focused asset model**: hostname, IP, MAC, VLAN, make/model, serial, firmware, location, owner, type, status, criticality, notes
- **Search & filter** by status, type, or free text across network fields
- **Dashboard stats** by status

## Requirements

- Python 3.8+ on Windows
- **Microsoft ODBC Driver 18 for SQL Server** installed on the host
  (download from Microsoft — it's what `pyodbc` talks to)
- A reachable SQL Server instance and a database (default name `AssetInventory`)

## Setup

```cmd
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

Then edit `config.py` with your SQL Server and AD settings — see **DB_SETUP.md** for the database side and **AD_SETUP.md** (from the helpdesk project — the AD section is identical) for directory configuration.

Create the target database once (the app creates the *tables* automatically, but not the database itself):

```sql
CREATE DATABASE AssetInventory;
```

## Run

**Development:**
```cmd
python app.py
```

**Production (with Waitress):**
```cmd
set SECRET_KEY=<long-random-hex-string>
set BACKDOOR_PASSWORD=<strong-password-for-localadmin>
python serve.py
```

Then open http://localhost:5000 (or http://server-ip:5000 from another machine on the OT network).

## First-time login

The app creates a local backdoor admin called `localadmin` on first run. Sign in with that account, change the password immediately via the Password link in the navbar, then have your AD users start logging in. Promote them to `agent` (can add/edit assets) or `admin` from the Users page.

## Permissions

| Action                  | User | Agent | Admin |
|-------------------------|------|-------|-------|
| View assets             | ✅    | ✅     | ✅     |
| Search / filter         | ✅    | ✅     | ✅     |
| Add asset               | ❌    | ✅     | ✅     |
| Edit asset              | ❌    | ✅     | ✅     |
| Delete asset            | ❌    | ❌     | ✅     |
| Manage user roles       | ❌    | ❌     | ✅     |
| Disable user accounts   | ❌    | ❌     | ✅     |

## File structure

```
assetdb/
├── app.py                  # Flask app + routes (MSSQL via pyodbc)
├── ad_auth.py              # Active Directory bind logic (identical to helpdesk)
├── config.py               # SQL Server + AD settings — edit this
├── serve.py                # Waitress production launcher
├── requirements.txt
├── README.md               # This file
├── DB_SETUP.md             # SQL Server connection guide
├── static/style.css        # University of Iowa themed (shared with helpdesk)
└── templates/*.html
```

## Production hardening

- Replace the SHA-256+static-salt local password hashing in `app.py` with bcrypt (only matters for the backdoor account; AD users don't use the local password column)
- Add CSRF protection (`flask-wtf`)
- Put it behind HTTPS — see **DEPLOYMENT_IIS.md** for the IIS + HttpPlatformHandler setup with a domain cert
- Use a least-privilege SQL login (db_datareader + db_datawriter on `AssetInventory` only) if using SQL auth instead of Windows auth
- Restrict the firewall rule for port 5000 to your OT subnet
- Daily backups of the `AssetInventory` database (native SQL Server backups, not a file copy)
