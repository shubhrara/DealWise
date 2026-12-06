"""Session-only browser storage for sign-in credentials.

Upstream Kotaemon keeps the username and PLAINTEXT password in ``localStorage`` so the
login page can sign the user in again after the browser restarts. DealWise rewrites the
three storage helpers in upstream's ``main.js`` so those two keys use ``sessionStorage``
(cleared when the tab/browser closes) and any credentials left in ``localStorage`` by an
earlier version are purged on read. Other keys keep their upstream behaviour.
"""

_STORAGE_JS_OLD = """  globalThis.setStorage = (key, value) => {
    localStorage.setItem(key, value);
  };
  globalThis.getStorage = (key, value) => {
    item = localStorage.getItem(key);
    return item ? item : value;
  };
  globalThis.removeFromStorage = (key) => {
    localStorage.removeItem(key);
  };"""

# DealWise: keep the sign-in credentials for the browser session only.
_STORAGE_JS_NEW = """  const dwCred = (key) => key === "username" || key === "password";
  globalThis.setStorage = (key, value) => {
    if (dwCred(key)) { localStorage.removeItem(key); }  // never leave a persistent copy
    (dwCred(key) ? sessionStorage : localStorage).setItem(key, value);
  };
  globalThis.getStorage = (key, value) => {
    if (dwCred(key)) { localStorage.removeItem(key); }  // purge legacy persisted credentials
    item = (dwCred(key) ? sessionStorage : localStorage).getItem(key);
    return item ? item : value;
  };
  globalThis.removeFromStorage = (key) => {
    localStorage.removeItem(key);
    sessionStorage.removeItem(key);
  };"""




class StoragePatchError(RuntimeError):
    pass


def patch_storage_js(js: str) -> str:
    """Return ``js`` with credential storage moved to sessionStorage.

    Raises StoragePatchError if upstream's helpers no longer match, so a future upstream
    change can never silently disable the protection.
    """
    if _STORAGE_JS_NEW in js:
        return js  # already patched
    if _STORAGE_JS_OLD not in js:
        raise StoragePatchError(
            "ktem main.js changed: cannot apply session-only credential storage. "
            "Update dealwise/ui/storage_js.py."
        )
    return js.replace(_STORAGE_JS_OLD, _STORAGE_JS_NEW)
