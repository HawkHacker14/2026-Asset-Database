# Utilities Network IP Database — User Guide

## What This Application Does

The Asset Inventory application is the internal system of record for the Utilities network —
networks, their subnets, and the devices on each subnet. It replaces manual spreadsheets
and gives everyone a single, searchable, always-current view of the network layout.

## Signing In

1. On the OT Network, enter the URL: `https://ipdatabase.utilities.uiowa.edu/login`
2. Enter your normal Active Directory (AD) username — the same one you use to log into
   your computer. Do not include the domain (e.g. use `jdoe`, not `UTILITIES\jdoe`).
3. Enter your AD password.
4. Click **Sign in**.

> **Note:** If you don't yet have an account, one is created automatically the first time you
> sign in — there's nothing to request in advance. Your access level is determined by your
> Active Directory group membership.

## Your Access Level

Every account has one of three roles, shown next to your name in the top-right corner:

- **User** — Can view and search all networks, subnets, and devices, and export data.
  Cannot add, edit, or delete records.
- **Agent** — Everything a User can do, plus adding and editing networks, subnets, and
  devices.
- **Admin** — Everything an Agent can do, plus deleting records, managing user accounts
  and roles, and viewing the audit log.

Roles for AD accounts are assigned automatically based on your Active Directory group
membership. If you believe your access level is incorrect, contact your system
administrator.

## Finding Information

### Browsing

The home page lists all Networks. Click a network to see its Subnets and click a subnet to
see its Devices. A breadcrumb trail at the top of each page shows where you are and lets
you jump back up a level.

### Searching

Use the search bar at the top of the Networks, Subnets, or Devices page to search across
everything at once — names, IP addresses, VLANs, MAC addresses, owners, and more.
Matching networks, subnets, and devices are all shown together on one results page.

## Adding or Updating a Record (Agent / Admin)

If you have Agent or Admin access, an editable form appears below each table:

- To add a new record, fill in the form and click **Add**.
- To update an existing record, click anywhere on its row in the table — the form below
  fills in automatically. Make your changes and click **Update Entry**.
- Click **Clear** at any time to empty the form and start over.

> **Note:** Every add, update, and delete is automatically recorded in the Audit Log,
> including who made the change and what changed.

## Exporting Data

From the Networks page, use the **CSV** or **Excel** buttons in the top-right corner to
download the full device inventory, including which network and subnet each device belongs
to.

## Changing Your Password

If you sign in with Active Directory, your password is managed by AD — change it the same
way you'd change your Windows login password, not in this application.

## Getting Help

If you're locked out, seeing an error, or believe your access level is wrong, contact your
system administrator.

## Revision History

| Revision | Date | Description of changes | Requested By | Edited By |
|---|---|---|---|---|
| Rev 1 | 2026-07-29 | First Draft | | Mark Holloway — ENGIE UI OT Cybersecurity Intern |
