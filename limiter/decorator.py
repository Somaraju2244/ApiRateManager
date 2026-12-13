from functools import wraps

from flask import current_app, make_response, request


def rate_limited(endpoint: str):
    """Guard a route with the policy for (caller's tier, endpoint)."""
    def wrap(view):
        @wraps(view)
        def guarded(*args, **kwargs):
            gateway = current_app.extensions["gateway"]
            merchant = gateway.merchant(request.headers.get("X-Api-Key"))
            if merchant is None:
                return {"error": "missing or unknown X-Api-Key"}, 401
            policy, limiter = gateway.limiter(merchant["tier"], endpoint)
            decision = limiter.allow(merchant["id"], gateway.clock())
            headers = {"RateLimit-Limit": policy.capacity or policy.limit,  # biggest burst allowed
                       "RateLimit-Remaining": decision.remaining}
            if not decision.allowed:
                headers["Retry-After"] = -(-decision.retry_after_ms // 1000)  # whole seconds, rounded up
                return {"error": "rate limit exceeded", "retry_after_ms": decision.retry_after_ms}, 429, headers
            response = make_response(view(*args, **kwargs))
            response.headers.update(headers)
            return response
        return guarded
    return wrap
