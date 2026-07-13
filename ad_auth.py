"""
Active Directory authentication using ldap3.
"""
import logging
from typing import Optional, Dict, Any

from ldap3 import Server, Connection, ServerPool, ALL, SIMPLE, SUBTREE, FIRST
from ldap3.core.exceptions import LDAPException

log = logging.getLogger(__name__)

# Exception for when User can be authenticated
class ADAuthError(Exception):
    pass

# AD Server cant be reachd
class ADUnavailableError(Exception):
    pass


def _cfg(config, key, default=None):
    """Read a config value from either a dict-like (Flask app.config) or an object."""
    if hasattr(config, 'get') and not hasattr(config, key):
        return config.get(key, default)
    return getattr(config, key, default)

# Create Server pool from AD_Servers list
def _build_pool(config) -> ServerPool:
    servers = [
        Server(s, get_info=ALL, connect_timeout=_cfg(config, 'AD_CONNECT_TIMEOUT', 5))
        for s in _cfg(config, 'AD_SERVERS', [])
    ]
    return ServerPool(servers, FIRST, active=True, exhaust=True)


def authenticate(username: str, password: str, config) -> Optional[Dict[str, Any]]:
    if not username or not password:
        return None

    pool = _build_pool(config)

    bind_user = f"{username}@{_cfg(config, 'AD_DOMAIN_FQDN')}"

    try:
        conn = Connection(
            pool,
            user=bind_user,
            password=password,
            authentication=SIMPLE,
            receive_timeout=_cfg(config, 'AD_RECEIVE_TIMEOUT', 10),
            auto_bind=False,
        )

    except LDAPException as e:
        log.error("Failed to construct LDAP connection: %s", e)
        raise ADUnavailableError(str(e))

    try:
        # With raise_exceptions=False (ldap3 default), bad credentials make bind()
        # return False rather than raise — handled below via conn.result.
        bound = conn.bind()
    except LDAPException as e:
        # Connection level failure — cant reach any DC
        log.warning("AD bind connection failed: %s", e)
        raise ADUnavailableError(str(e))

    if not bound:
        # bind() returned False, usually wrong password
        if conn.result and conn.result.get('result') == 49:  # invalidCredentials
            return None
        # Some other failure — treat as unavailable so backdoor still works
        log.warning("AD bind returned False: %s", conn.result)
        raise ADUnavailableError(str(conn.result))

    # Search for the user's attributes
    try:
        login_attr = _cfg(config, 'AD_LOGIN_ATTRIBUTE', 'sAMAccountName')
        search_filter = f"({login_attr}={_escape_filter(username)})"
        conn.search(
            search_base=_cfg(config, 'AD_BASE_DN'),
            search_filter=search_filter,
            search_scope=SUBTREE,
            attributes=['sAMAccountName', 'displayName', 'mail', 'userPrincipalName', 'memberOf'],
        )

        if not conn.entries:
            log.warning("User %s authenticated but not found in directory search", username)
            return None

        entry = conn.entries[0]
        groups = [str(g) for g in (entry.memberOf.values if 'memberOf' in entry else [])]

        # Optional group restriction
        required_group = _cfg(config, 'AD_REQUIRED_GROUP')
        if required_group:
            required = required_group.lower()
            if not any(g.lower() == required for g in groups):
                log.info("User %s denied: not a member of required group", username)
                return None

        email = ''
        if 'mail' in entry and entry.mail.value:
            email = str(entry.mail.value)
        elif 'userPrincipalName' in entry and entry.userPrincipalName.value:
            email = str(entry.userPrincipalName.value)

        display_name = str(entry.displayName.value) if 'displayName' in entry and entry.displayName.value else username

        return {
            'username': str(entry.sAMAccountName.value).lower(),
            'display_name': display_name,
            'email': email,
            'groups': groups,
        }
    finally:
        conn.unbind()


def _escape_filter(s: str) -> str:
    """Escape special characters in an LDAP filter value (RFC 4515)."""
    out = []
    for ch in s:
        if ch == '\\':
            out.append('\\5c')
        elif ch == '*':
            out.append('\\2a')
        elif ch == '(':
            out.append('\\28')
        elif ch == ')':
            out.append('\\29')
        elif ch == '\x00':
            out.append('\\00')
        else:
            out.append(ch)
    return ''.join(out)
