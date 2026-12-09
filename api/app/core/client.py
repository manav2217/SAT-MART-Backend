"""Who is calling, as far as the network can tell."""

from starlette.requests import Request


def client_address(request: Request, trusted_hops: int) -> str:
    """The caller's IP address.

    Each trusted proxy in front of the API (Google's front end on Cloud Run)
    appends the address it received the request from to X-Forwarded-For. The
    left part of that header is written by the caller and cannot be trusted, so
    the address is counted from the right: with one trusted proxy, the last entry.
    """
    if trusted_hops > 0:
        hops = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",")]
        hops = [hop for hop in hops if hop]
        if len(hops) >= trusted_hops:
            return hops[-trusted_hops]
    return request.client.host if request.client else "unknown"
