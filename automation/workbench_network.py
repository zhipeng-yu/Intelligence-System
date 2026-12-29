"""Use the signed-in user's existing Windows network settings."""
import re
import urllib.request


def desktop_proxy():
    """Only the explicit Windows HTTPS setting, never environment variables or PAC."""
    try:
        value = urllib.request.getproxies_registry().get("https", "")
    except (AttributeError, OSError, ValueError):
        return None
    match = re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})/?",
                         value, re.ASCII | re.IGNORECASE)
    if not match or not 0 < int(match[2]) <= 65535:
        return None
    # Never resolve localhost via DNS or the hosts file.
    return ("::1" if match[1] == "[::1]" else "127.0.0.1", int(match[2]))


def inherit_https_proxy(env):
    # The Windows HTTP client consults Internet Settings. The Responses
    # WebSocket client needs the same route named in its process environment.
    if any(k.upper() in ("HTTPS_PROXY", "ALL_PROXY") for k in env):
        return
    proxy = desktop_proxy()
    if not proxy:
        return
    address, port = proxy
    host = f"[{address}]" if ":" in address else address
    env["HTTPS_PROXY"] = f"http://{host}:{port}"
    # Keep local MCP, preview servers and browser control on loopback.
    key = next((k for k in env if k.upper() == "NO_PROXY"), "NO_PROXY")
    bypass = [v.strip() for v in env.get(key, "").split(",") if v.strip()]
    for name in ("localhost", "127.0.0.1", "::1"):
        if name not in bypass:
            bypass.append(name)
    env[key] = ",".join(bypass)
