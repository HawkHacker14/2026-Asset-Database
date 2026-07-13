# Utilities Network Web Interface — Application Workflow

A Flask-based OT/IT network asset-inventory application. It manages a three-tier
hierarchy of **Networks → Subnets → Devices** stored in a Microsoft SQL Server
database (`Utilities`), authenticates users against Active Directory (with a local
backdoor admin fallback), gates every mutation behind role-based access control,
and records every create/update/delete in an audit log.

---

## 1. Runtime topology

```
Browser  ──HTTPS──▶  IIS (TLS termination, reverse proxy)
                          │  X-Forwarded-* headers
                          ▼
                     HttpPlatformHandler ──▶ Waitress (WSGI)
                          │  ProxyFix trusts 1 proxy hop
                          ▼
                     Flask app  ──pyodbc──▶  SQL Server  (Utilities DB)
                          │
                          └──ldap3 / LDAPS──▶  sbx-DC-01.SBX.edu  (Active Directory)
```

- **Dev entrypoint:** `python app.py` → `init_db()` then `app.run(127.0.0.1:5000, debug=True)`.
- **Prod entrypoint:** `python serve.py` (Waitress) behind IIS `HttpPlatformHandler`,
  which supplies the listen port via the `HTTP_PLATFORM_PORT` env var.
- **Proxy hardening:** when `BEHIND_PROXY=true`, `ProxyFix` is applied and session
  cookies are set `Secure` + `HttpOnly` + `SameSite=Lax`.
- **CSRF:** off by default (`CSRF_ENABLED`); turning it on requires a
  `csrf_token()` hidden field in every POST form or those POSTs 400.

---

## 2. Startup / initialization (`init_db`)

Runs once on launch. It **only creates app-owned tables** — the inventory tables
(`NETWORK`, `SUBNET`, `SUBNET_DEVICES`) are pre-existing/legacy and left untouched.

1. Create `users` table if missing (id, username, email, display_name,
   password_hash, `auth_source` = `local`|`ad`, `role`, `is_active`, timestamps).
2. Create `audit_log` table + a descending index on `occurred_at`.
3. Seed the **backdoor admin** (`localadmin`) with the default password hashed via
   PBKDF2-SHA256, logging a warning to change it immediately.

---

## 3. Request lifecycle (every request)

```
Request ─▶ current_user() loads session['user_id'] ─▶ user cached on flask.g
        ─▶ @login_required?  no user → redirect /login
        ─▶ @role_required?   wrong role → flash + redirect dashboard
        ─▶ view runs inside `with get_db()` transaction
        ─▶ commit on success / rollback on exception / always close
        ─▶ render template  (user injected globally via context_processor)
```

- `get_db()` is a context manager yielding a pyodbc connection: **commit on clean
  exit, rollback on any exception, close in `finally`.**
- `current_user()` hits the DB at most once per request (cached on `flask.g`) and
  only returns active users.
- Table names come only from config, bracket-quoted (`T_NET`/`T_SUB`/`T_DEV`);
  all user values are passed as parameterized `?` placeholders.

---

## 4. Authentication workflow (`/login`)

Already-authenticated users are bounced straight to the dashboard. On POST, the
username is lowercased and routed down one of three paths:

```
                 ┌─ username == backdoor ('localadmin') ─────────────┐
POST /login ─────┤                                                   │
                 ├─ AD_ENABLED ─────────────────────────────────────┐│
                 └─ else → AD disabled & not backdoor → reject       ││
                                                                     ││
 Backdoor path:                                                      ▼▼
   look up local user ─▶ verify_password() ─▶ ok? set user_id
     • supports werkzeug (method$salt$hash) AND legacy static-salt SHA-256
     • legacy hashes are transparently re-hashed to PBKDF2 on success

 AD path (ad_auth.authenticate):
   build ServerPool(FIRST, active, exhaust) from AD_SERVERS
   ─▶ SIMPLE bind as  username@sbx.edu
        • bind False + result 49 (invalidCredentials) → return None (bad pw)
        • LDAPException / other failure → raise ADUnavailableError
   ─▶ subtree search on sAMAccountName under DC=sbx,DC=edu
        • fetch displayName, mail, userPrincipalName, memberOf
        • optional AD_REQUIRED_GROUP membership check
   ─▶ return {username, display_name, email, groups}
   ─▶ upsert_ad_user(): update existing or auto-provision new 'ad' user (role 'user')
```

On success: `session.clear()` → set `user_id` → `session.permanent = True`
(12-hour lifetime) → welcome flash → redirect to dashboard.

**Availability fallback:** if AD can't be reached, the app tells the user to sign
in with a local account — the backdoor admin still works when the directory is down.
`/logout` simply clears the session.

---

## 5. Authorization (roles)

Three roles, enforced by the `@role_required(*roles)` decorator:

| Role    | Networks / Subnets / Devices        | Admin area |
|---------|-------------------------------------|------------|
| `user`  | **read-only** (view, search, export)| no         |
| `agent` | create + update                     | no         |
| `admin` | create + update + **delete**        | yes        |

Deletes are admin-only across all three levels. AD users are provisioned as `user`
by default; an admin can promote them.

---

## 6. Data model & the natural-key hierarchy

This is a **legacy schema with no foreign keys**, so the app maintains referential
integrity manually.

```
NETWORK ──(NETWORK_NAME)──▶ SUBNET.Network_Name        [parent link by name]
SUBNET  ──(VLAN)──────────▶ SUBNET_DEVICES.VLAN         [child link by VLAN #]
```

- **Network** key: `NETWORK_NAME` (string). Route param `network_id` carries the name.
- **Subnet** key: `Subnet` (smallint number); parent = `Network_Name`; devices attach
  via its `VLAN`. `Subnet`, `VLAN`, `Maximum_Hosts` are required integers.
- **Device** key: `IP` (string); links to its subnet by matching `VLAN` (nullable).

Because links are by value, the app **re-points children whenever a key changes**
(see updates below).

---

## 7. CRUD workflows

Every mutation follows the same shape: collect + strip form fields → validate →
coerce integer columns → uniqueness check → execute inside one transaction →
`record_audit()` in that *same* transaction → flash → redirect.

### Networks (Level 1)
- **View** `/` (dashboard): lists networks with a per-network subnet-count badge.
- **Add** `/networks/add` (agent+): require `NETWORK_NAME`, reject duplicates, insert, audit `create`.
- **Update** `/networks/<name>/update` (agent+): diff before/after; **if renamed, re-point
  all child subnets' `Network_Name`**; audit only changed fields.
- **Delete** `/networks/<name>/delete` (admin): **manual cascade** — for each child subnet,
  delete its devices (by VLAN) → delete subnets → delete the network, all in one transaction.

### Subnets (Level 2)
- **View** `/networks/<name>`: subnets under a network, each with a device-count badge.
- **Add** `/networks/<name>/subnets/add` (agent+): require `Name`, coerce ints, reject
  duplicate `Subnet` #, insert with parent `Network_Name`, audit.
- **Update** `/subnets/<id>/update` (agent+): **if the VLAN changed, re-point child devices**
  from the old VLAN to the new one; audit changes.
- **Delete** `/subnets/<id>/delete` (admin): delete the subnet's devices (by VLAN) then the subnet.

### Devices (Level 3)
- **View** `/subnets/<id>`: devices whose `VLAN` matches this subnet.
- **Add** `/subnets/<id>/devices/add` (agent+): require `IP`, reject duplicate IP; if VLAN
  left blank, **inherit the subnet's VLAN**; insert, audit.
- **Update** `/devices/<ip>/update` (agent+): diff + audit; redirect resolves the owning
  subnet number from the device's VLAN.
- **Delete** `/devices/<ip>/delete` (admin): delete by IP, audit.

---

## 8. Global search (`/search`)

Escapes SQL-Server `LIKE` wildcards (`[`, `%`, `_`) so they match literally, then
runs a parameterized `LIKE '%q%'` across **all columns of all three levels**
(integer columns are `CAST` to text first). Subnet and device results are joined
back up to show their parent network / subnet names. Returns a combined count.

---

## 9. Export (device leaf records)

`/export/csv` and `/export/xlsx` (any logged-in user) pull every device joined up
to its subnet and network, then stream a timestamped file.

- **Formula-injection guard:** any cell starting with `= + - @` (or tab/CR) is
  prefixed with `'` so spreadsheets treat it as literal text.
- XLSX (via `openpyxl`) adds a styled header row, column widths, and a frozen header.

---

## 10. Audit logging (`record_audit` + `/admin/audit`)

- Written in the **same transaction** as the change it describes, so an audit row
  never survives a rolled-back mutation.
- Captures who (user id + username, or `system`), action, entity type/key/label,
  and a JSON `{field: [old, new]}` diff for updates.
- `/admin/audit` (admin) shows the latest 500 entries with optional action/entity
  filters and parses the JSON changes for display.

---

## 11. Admin & account management

- `/admin/users` (admin): list all users, most-recently-active first.
- `/admin/users/<id>/role` (admin): change role (`user`/`agent`/`admin`); can't
  change your own — audited.
- `/admin/users/<id>/toggle-active` (admin): enable/disable; can't deactivate
  yourself — audited.
- `/admin/change-password` (local users only): AD users are told to change their
  password in Active Directory; local users verify current password, enforce 8-char
  minimum + confirmation match.

---

## 12. Route map

| Method | Path | Min role | Purpose |
|--------|------|----------|---------|
| GET/POST | `/login` | anon | Backdoor or AD login |
| GET | `/logout` | any | Clear session |
| GET | `/` | user | Dashboard (networks) |
| POST | `/networks/add` | agent | Add network |
| GET | `/networks/<name>` | user | View network's subnets |
| POST | `/networks/<name>/update` | agent | Update network (re-points subnets on rename) |
| POST | `/networks/<name>/delete` | admin | Delete network + cascade |
| POST | `/networks/<name>/subnets/add` | agent | Add subnet |
| GET | `/subnets/<id>` | user | View subnet's devices |
| POST | `/subnets/<id>/update` | agent | Update subnet (re-points devices on VLAN change) |
| POST | `/subnets/<id>/delete` | admin | Delete subnet + devices |
| POST | `/subnets/<id>/devices/add` | agent | Add device |
| POST | `/devices/<ip>/update` | agent | Update device |
| POST | `/devices/<ip>/delete` | admin | Delete device |
| GET | `/search` | user | Cross-level search |
| GET | `/export/csv` · `/export/xlsx` | user | Export devices |
| GET | `/admin/users` | admin | User management |
| POST | `/admin/users/<id>/role` | admin | Change role |
| POST | `/admin/users/<id>/toggle-active` | admin | Enable/disable user |
| GET/POST | `/admin/change-password` | any (local only) | Change local password |
| GET | `/admin/audit` | admin | Audit log viewer |
| GET | `/api/networks` | user | JSON list of networks |

---

## Cross-cutting practices

- **Parameterized queries everywhere** — user input never concatenated into SQL;
  only config-sourced table names are interpolated (bracket-quoted).
- **Single-transaction mutations** — the data change and its audit row commit or roll
  back together.
- **Manual referential integrity** — no FKs, so renames re-point children and deletes
  cascade by hand.
- **Defense in depth** — LDAPS binds, session-cookie hardening behind the proxy,
  spreadsheet formula-injection neutralization, LDAP filter escaping, and legacy
  password-hash upgrade-on-login.
