"""
Configuration for the IP Database app.

"""
import os
from datetime import timedelta


class Config:
    # ---------- Flask ----------
    SECRET_KEY = os.environ.get('SECRET_KEY', 'change-me-in-production-' + os.urandom(16).hex())

    # Enable Flask-WTF CSRF protection on all POST routes. Requires:
    #   1. pip install flask-wtf
    #   2. <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
    #      inside EVERY <form method="post"> in the templates.
    # Turn on once the templates are updated — POSTs will 400 without the token.
    CSRF_ENABLED = os.environ.get('CSRF_ENABLED', 'false').lower() in ('1', 'true', 'yes')

    # How long a "permanent" login session lasts (Flask default is 31 days).
    PERMANENT_SESSION_LIFETIME = timedelta(hours=12)

    # Set to True when running behind IIS (or any reverse proxy) so the app trusts
    # X-Forwarded-* headers and generates correct https:// URLs. Leave False for
    # standalone Waitress or NSSM-without-proxy deployments.
    BEHIND_PROXY = os.environ.get('BEHIND_PROXY', 'false').lower() in ('1', 'true', 'yes')

    # Port Waitress binds to. Behind IIS HttpPlatformHandler this is supplied
    # automatically via the HTTP_PLATFORM_PORT env var (see serve.py).
    LISTEN_PORT = int(os.environ.get('LISTEN_PORT', '5001'))
    # Bind host. Use 127.0.0.1 when IIS proxies to it (don't expose Waitress directly);
    # use 0.0.0.0 only when Waitress is the public listener.
    LISTEN_HOST = os.environ.get('LISTEN_HOST', '0.0.0.0')

    # ---------- Database (Microsoft SQL Server) ----------
    DB_DRIVER   = os.environ.get('DB_DRIVER', 'ODBC Driver 17 for SQL Server')
    DB_SERVER   = os.environ.get('DB_SERVER', 'MC-DATA-SRV')
    DB_DATABASE = os.environ.get('DB_DATABASE', 'IPDB_Test')
    DB_PORT     = os.environ.get('DB_PORT', '1433')

    DB_AUTH = os.environ.get('DB_AUTH', 'windows')   # 'windows' or 'sql'
    DB_USERNAME = os.environ.get('DB_USERNAME', '')
    DB_PASSWORD = os.environ.get('DB_PASSWORD', '')

    DB_TRUST_SERVER_CERT = os.environ.get('DB_TRUST_SERVER_CERT', 'yes')
    DB_ENCRYPT = os.environ.get('DB_ENCRYPT', 'yes')

    # ---------- Table names ----------
    # Set these to the EXACT names of your existing tables in the Utilities DB.

    TABLE_NETWORKS = os.environ.get('TABLE_NETWORKS', 'NETWORK')
    TABLE_SUBNETS  = os.environ.get('TABLE_SUBNETS',  'SUBNET')
    TABLE_DEVICES  = os.environ.get('TABLE_DEVICES',  'SUBNET_DEVICES')

    # Devices link to a subnet by VLAN: a device's VLAN (smallint, nullable)
    # is matched against a subnet's VLAN (smallint, required).

    # ---------- Active Directory ----------
    AD_ENABLED = True

    AD_SERVERS = [
        'ldaps://Utilities.uiowa.edu',

    ]

    AD_DOMAIN = 'Utilities'
    AD_DOMAIN_FQDN = 'utilities.uiowa.edu'
    AD_BASE_DN = 'DC=utilities,DC=uiowa,DC=edu'

    AD_LOGIN_ATTRIBUTE = 'sAMAccountName'
    AD_REQUIRED_GROUP = None

    # Members of these AD groups (matched by CN) are automatically granted the
    # corresponding app role on login. Checked highest-privilege first, so
    # someone in both groups gets 'admin'. This only ever promotes — it never
    # demotes someone who already has a higher role but isn't (or is no
    # longer) a member of the mapped group.
    AD_AGENT_ROLE_GROUP = os.environ.get('AD_AGENT_ROLE_GROUP', 'Domain Admins')
    AD_ADMIN_ROLE_GROUP = os.environ.get('AD_ADMIN_ROLE_GROUP', 'MC-IPDatabase-Admins')

    AD_CONNECT_TIMEOUT = 5
    AD_RECEIVE_TIMEOUT = 10

    # ---------- Local backdoor admin ----------
    BACKDOOR_USERNAME = 'localadmin'
    BACKDOOR_DEFAULT_PASSWORD = os.environ.get('BACKDOOR_PASSWORD', 'changeme-on-first-login')
