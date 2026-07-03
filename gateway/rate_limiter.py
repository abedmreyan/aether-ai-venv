"""
rate_limiter.py — Per-API-key rate limiting using slowapi.
"""
from slowapi import Limiter
from slowapi.util import get_remote_address

# Key function returns API key header value if present, else IP
def _key_func(request):
    return request.headers.get("X-API-Key") or get_remote_address(request)

limiter = Limiter(key_func=_key_func)
