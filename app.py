"""Payment gateway API. Run: flask --app app run"""
import os
from dataclasses import asdict
from pathlib import Path

from flask import Flask, request

from limiter.decorator import rate_limited
from limiter.policies import Gateway, UnknownName, now_ms
from limiter.traffic import PATTERNS, Traffic


def create_app(data_dir=Path(__file__).parent / "data", clock=now_ms):
    app = Flask(__name__)
    gateway = app.extensions["gateway"] = Gateway.from_dir(data_dir, clock)
    traffic = Traffic()

    def body() -> dict:
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict):
            raise ValueError("body must be a JSON object")
        return data

    @app.errorhandler(UnknownName)
    def not_found(e):
        return {"error": str(e)}, 404

    @app.errorhandler(ValueError)
    def bad_request(e):
        return {"error": str(e)}, 400

    # --- Merchant API: rate limited --------------------------------------------------
    @app.post("/v1/payments")
    @rate_limited("payments")
    def create_payment():
        return {"status": "payment accepted"}

    @app.get("/v1/payments/<payment_id>")
    @rate_limited("status")
    def payment_status(payment_id):
        return {"id": payment_id, "status": "captured"}

    @app.post("/v1/reports")
    @rate_limited("reports")
    def create_report():
        return {"status": "report queued"}

    # --- Admin API: change limits and tiers while running (no auth: demo only) ----------
    @app.get("/admin/policies")
    def list_policies():
        return gateway.policies()

    @app.put("/admin/policies/<tier>/<endpoint>")
    def update_policy(tier, endpoint):
        return asdict(gateway.set_policy(tier, endpoint, body()))

    @app.get("/admin/merchants")
    def list_merchants():
        return gateway.merchants()

    @app.put("/admin/merchants/<merchant_id>")
    def update_merchant(merchant_id):
        return gateway.set_tier(merchant_id, body().get("tier"))

    @app.put("/admin/shadow")
    def set_shadow_mode():
        enabled = body().get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false")
        gateway.shadow_mode = enabled
        return {"enabled": enabled}

    # --- Live view: what the dashboard reads ----------------------------------------------
    @app.get("/api/events")
    def events():
        found = gateway.events.since(request.args.get("after", 0, type=int))
        return {"events": found, "shadow_mode": gateway.shadow_mode}

    @app.get("/api/inspect/<merchant_id>/<endpoint>")
    def inspect(merchant_id, endpoint):
        merchant = gateway.merchant_by_id(merchant_id)
        policy, limiter, shadows = gateway.limiter(merchant["tier"], endpoint)
        now = gateway.clock()
        state = {name: s.inspect(merchant_id, now) for name, s in shadows.items()}
        return {"now": now, "tier": merchant["tier"], "policy": asdict(policy),
                "state": {policy.algorithm: limiter.inspect(merchant_id, now), **state}}

    # --- Virtual merchants: real HTTP traffic against this server -----------------------
    def own_url():
        # Call this same process directly, not through a public URL or proxy.
        return f"http://127.0.0.1:{os.environ.get('PORT') or request.environ['SERVER_PORT']}"

    @app.get("/api/traffic")
    def list_traffic():
        patterns = {name: {"count": cls.defaults[0], "interval_ms": cls.defaults[1], "about": cls.__doc__}
                    for name, cls in PATTERNS.items()}
        return {"runs": traffic.runs(), "patterns": patterns}

    @app.post("/api/traffic")
    def start_traffic():
        b = body()
        merchant = gateway.merchant_by_id(b.get("merchant"))
        run = traffic.start(own_url(), merchant, b.get("endpoint"), b.get("pattern"),
                            b.get("count"), b.get("interval_ms"), gateway.clock)
        return run, 201

    @app.delete("/api/traffic")
    def stop_all_traffic():
        return {"stopped": traffic.stop()}

    @app.delete("/api/traffic/<int:run_id>")
    def stop_traffic(run_id):
        return {"stopped": traffic.stop(run_id)}

    return app


app = create_app()
