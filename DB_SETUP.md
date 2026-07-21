# SQL Server Setup Guide

This app stores everything in Microsoft SQL Server via `pyodbc` and the Microsoft ODBC driver. Here's how to wire it up.

## 1. Install the ODBC driver

On the Windows host that runs the app, install **Microsoft ODBC Driver 18 for SQL Server** (free download from Microsoft). This is the bridge `pyodbc` uses — without it you'll get an error like *"Can't open lib 'ODBC Driver 18 for SQL Server'"*.

To confirm it's installed, run in PowerShell:
```powershell
Get-OdbcDriver | Where-Object Name -like "*SQL Server*"
```
You should see `ODBC Driver 18 for SQL Server` in the list. If you have Driver 17 instead, set `DB_DRIVER` in `config.py` to `ODBC Driver 17 for SQL Server`.

## 2. Create the database

The app auto-creates its **tables** but not the database. Create it once, on the SQL box (SSMS or sqlcmd):
```sql
CREATE DATABASE AssetInventory;
```

## 3. Choose how the app authenticates to SQL Server

There are two options — set `DB_AUTH` in `config.py` accordingly.

### Option A — Windows authentication (recommended on a domain)
The app connects as whatever Windows account runs it (e.g. the service account). No DB password stored anywhere.

```python
DB_AUTH = 'windows'
DB_SERVER = 'SQLSRV01'          # or 'SQLSRV01\\INSTANCE' for a named instance
DB_DATABASE = 'AssetInventory'
```

Then grant that Windows account access in SQL Server:
```sql
CREATE LOGIN [SBX\svc-assetdb] FROM WINDOWS;
USE AssetInventory;
CREATE USER [SBX\svc-assetdb] FOR LOGIN [SBX\svc-assetdb];
ALTER ROLE db_datareader ADD MEMBER [SBX\svc-assetdb];
ALTER ROLE db_datawriter ADD MEMBER [SBX\svc-assetdb];
-- needed for first-run table creation:
ALTER ROLE db_ddladmin ADD MEMBER [SBX\svc-assetdb];
```
(You can drop `db_ddladmin` after the first successful run, once tables exist.)

### Option B — SQL Server authentication
Use a dedicated SQL login. Set these as **environment variables**, not in the file:

```python
DB_AUTH = 'sql'
```
```cmd
set DB_USERNAME=assetdb_app
set DB_PASSWORD=<strong-password>
```

Create the login:
```sql
CREATE LOGIN assetdb_app WITH PASSWORD = '<strong-password>';
USE AssetInventory;
CREATE USER assetdb_app FOR LOGIN assetdb_app;
ALTER ROLE db_datareader ADD MEMBER assetdb_app;
ALTER ROLE db_datawriter ADD MEMBER assetdb_app;
ALTER ROLE db_ddladmin ADD MEMBER assetdb_app;
```

## 4. Encryption / certificate trust

Driver 18 encrypts connections by default and validates the server certificate. On an offline OT network your SQL box usually has a self-signed cert that won't validate, which throws an SSL error. The config defaults handle this:

```python
DB_ENCRYPT = 'yes'
DB_TRUST_SERVER_CERT = 'yes'   # trusts the self-signed cert
```

This keeps the connection **encrypted** but skips CA-chain validation — appropriate for an isolated network. If you deploy a proper cert from an internal CA, set `DB_TRUST_SERVER_CERT = 'no'` for strict validation.

## 5. Make sure SQL Server accepts the connection

- **TCP/IP enabled**: SQL Server Configuration Manager → SQL Server Network Configuration → Protocols → TCP/IP = Enabled (then restart the SQL service).
- **Port reachable**: default is 1433. From the app host:
  ```powershell
  Test-NetConnection SQLSRV01 -Port 1433
  ```
- **Named instances** use dynamic ports; either set a static port, or include the instance name in `DB_SERVER` (e.g. `SQLSRV01\INSTANCE`) and make sure the SQL Browser service is running.

## 6. Test the connection before deploying

From the venv:
```cmd
cd C:\Apps\assetdb
venv\Scripts\activate
python -c "from app import _connection_string; import pyodbc; pyodbc.connect(_connection_string(), timeout=10); print('Connected OK')"
```

`Connected OK` means you're good. A failure prints the ODBC error — the most common are a missing driver (step 1), a closed port (step 5), or a cert error (step 4).

## 7. First run

```cmd
python app.py
```
On first start the app creates the `users` and `assets` tables and seeds the `localadmin` backdoor account. Watch the console for the "Created backdoor admin" warning, then sign in and change the password.

## Schema reference

The app creates two tables:

**users** — mirrors AD users + holds the local backdoor account (same design as the helpdesk app).

**assets** — one row per asset:

| Column        | Type            | Notes                                        |
|---------------|-----------------|----------------------------------------------|
| id            | INT IDENTITY    | primary key                                  |
| hostname      | NVARCHAR(256)   | required                                     |
| ip_address    | NVARCHAR(45)    | IPv4 or IPv6                                 |
| mac_address   | NVARCHAR(17)    |                                              |
| vlan          | NVARCHAR(32)    |                                              |
| make / model  | NVARCHAR(128)   |                                              |
| serial        | NVARCHAR(128)   |                                              |
| firmware      | NVARCHAR(128)   |                                              |
| location      | NVARCHAR(256)   | site / cell / cabinet                        |
| owner         | NVARCHAR(256)   |                                              |
| asset_type    | NVARCHAR(32)    | plc, hmi, rtu, switch, sensor, server, …     |
| status        | NVARCHAR(20)    | active / maintenance / inactive / decommissioned |
| criticality   | NVARCHAR(20)    | low / medium / high / critical               |
| notes         | NVARCHAR(MAX)   |                                              |
| created_by    | INT             | FK → users.id                                |
| created_at / updated_at | DATETIME2 |                                            |

To add a column later, just `ALTER TABLE assets ADD ...` in SQL and add the field to the form template and the insert/update statements in `app.py`.
