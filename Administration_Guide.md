# Utilities Network IP Database — Maintenance & Administration Guide

## System Overview

The application is a Flask web app served by Waitress, running under IIS via
HttpPlatformHandler. It reads and writes to a Microsoft SQL Server database and
authenticates users against Active Directory.

| Component | Detail |
|---|---|
| Web framework | Flask (Python), served by Waitress |
| Web server / reverse proxy | IIS with HttpPlatformHandler |
| Database | Microsoft SQL Server (pyodbc / ODBC Driver 17) |
| Authentication | Active Directory via LDAPS (ldap3), plus one local 'backdoor' admin account |
| App location | `C:\Apps\assetdb` |
| Python environment | Virtual env at `C:\Apps\assetdb\venv` |

## File Layout

- `app.py` — main application: routes, database access, authentication logic
- `ad_auth.py` — Active Directory bind/search logic
- `config.py` — all configuration defaults (DB, AD, sessions, roles)
- `serve.py` — production launcher (Waitress), reads `HTTP_PLATFORM_PORT` from IIS
- `web.config` — IIS HttpPlatformHandler configuration and environment variables (secrets live here)
- `static/style.css` — all application styling
- `static/img/logo.png` — organization logo, referenced by CSS
- `templates/` — all page templates
- `logs/` — stdout logs can be used to troubleshoot errors if they occur

## Configuration & Secrets

Non-secret defaults live in `config.py`. Anything sensitive is supplied as an environment
variable in `web.config`, which overrides the `config.py` default.

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | Signs session cookies. Must be a fixed value — if left unset, a new random key is generated on every restart, which silently logs everyone out. |
| `BACKDOOR_PASSWORD` | Password for the local 'localadmin' emergency account. Only takes effect the first time that account is created (see Section 6). |
| `BEHIND_PROXY` | Set to `true` when running behind IIS with HTTPS. Enables secure, HTTP-only session cookies. |
| `DB_AUTH` | `windows` (default) or `sql`. See Section 4. |
| `DB_USERNAME` / `DB_PASSWORD` | Only used when `DB_AUTH=sql`. |
| `AD_AGENT_ROLE_GROUP` | AD group auto-promoted to the Agent role (default: Domain Admins). |
| `AD_ADMIN_ROLE_GROUP` | AD group auto-promoted to the Admin role (default: xx-IPDatabase-Admins). |

> **Caution:** `web.config` contains plaintext secrets. Restrict its file permissions to
> SYSTEM, Administrators, and the IIS app pool identity only.

### App-owned tables

On every startup, the app creates two tables if they don't already exist: `users` (accounts,
roles, password hashes) and `audit_log` (a record of every create/update/delete). The
underlying network/subnet/device tables (`NETWORK`, `SUBNET`, `SUBNET_DEVICES` by
default) are expected to already exist and are never created by the app.

## Active Directory Integration

Configured in `config.py`: `AD_SERVERS` (LDAPS URL), `AD_DOMAIN_FQDN`, and
`AD_BASE_DN` (the search base as a distinguished name, e.g.
`DC=utilities,DC=uiowa,DC=edu`).

> **Caution:** `AD_BASE_DN` must not contain any spaces around the commas, and each DC
> component must be spelled exactly right — a malformed DN causes every AD login attempt
> to fail with an `LDAPInvalidDnError`.

### Role assignment

On every successful AD login, the app checks the user's AD group membership and maps it
to an application role:

- Member of `AD_ADMIN_ROLE_GROUP` (default: MC-IPDatabase-Admins) → **Admin**
- Member of `AD_AGENT_ROLE_GROUP` (default: Domain Admins) → **Agent**
- Neither → role is left as-is (defaults to **User** for brand-new accounts)

> **Note:** This only ever promotes automatically — it never demotes someone who already
> has a higher role than their current group membership implies. Removing someone from an
> AD group does not automatically revoke elevated access in the app; change their role
> manually on the Users page if needed.

## Managing Users & Roles

Admins can manage accounts from the Users page (top navigation → Users, visible to
Admins only):

- Change a user's role (User / Agent / Admin)
- Disable or re-enable an account

Every role change and status change is written to the Audit Log automatically.

## Backups

Back up the SQL Server database (`IPDB_Test`, or your configured `DB_DATABASE`) on a
regular schedule using your normal SQL Server backup process — this covers the
network/subnet/device data as well as the app's own `users` and `audit_log` tables.

Separately, keep a copy of `web.config` in a secure location (e.g. a password manager or
restricted internal share) — it is not stored anywhere else and contains the only copy of
`SECRET_KEY` and the current backdoor password.

## Logs

HttpPlatformHandler writes a new timestamped log file on every process start:


Always check the newest file — older ones are from previous process starts and can be
misleading if read out of order.

## Restarting the Application

Recycle the IIS app pool to restart the app cleanly (this re-runs the startup database
checks and picks up any `web.config` changes):


> **Note:** For manual testing outside of IIS, always launch with the virtual environment's
> own interpreter, not the system `python` command:


## Updating Python Dependencies (Offline / Air-Gapped)

This server has no direct internet access, so packages must be downloaded on a separate
connected machine and transferred over.

1. On a connected machine, download the exact wheel file(s) needed from the package's
   PyPI 'Download files' page — copy the direct file link (starts with
   `files.pythonhosted.org`), not the project page URL.
2. Verify the file downloaded correctly before transferring it — check the file size looks
   reasonable, and ideally compare a SHA256 hash against the one PyPI publishes:


3. Transfer the verified `.whl` file(s) to `C:\pip-wheels` (or your chosen local folder) on
the app server.
4. Install from the local folder — no network access required:


> **Caution:** For packages with compiled components (e.g. `pyodbc`, `MarkupSafe`), the
> wheel filename must match the exact Python version and architecture in use — for example
> `pyodbc-5.3.0-cp314-cp314-win_amd64.whl` for a standard 64-bit Python 3.14 install. A
> `cp314t` (free-threaded) or `win_arm64` wheel will not be installed.

## Common Issues & Fixes

| Symptom | Likely Cause / Fix |
|---|---|
| `Login failed for user DOMAIN\MACHINENAME$` | The Windows-auth machine account has no SQL login. |
| `LDAPInvalidDnError: character ' ' not allowed` | `AD_BASE_DN` has a stray space or typo. See Section 5. |
| `ModuleNotFoundError` after a fresh install | A dependency didn't install (wrong Python-version wheel, or a corrupted/partial file transfer). Re-verify and reinstall. |
| 502.3 Bad Gateway from IIS | The Python process failed to start. Check the newest file in `logs\` for the actual traceback — most often a missing dependency or a database connection failure during startup. |
| A user's role won't update automatically from AD | Role mapping only ever promotes, never demotes, by design. Change their role manually on the Users page if a downgrade is needed. |

## Revision History

| Revision | Date | Description of changes | Requested By | Edited By |
|---|---|---|---|---|
| Rev 1 | 2026-07-29 | First Draft | | Mark Holloway — ENGIE UI OT Cybersecurity Intern |
