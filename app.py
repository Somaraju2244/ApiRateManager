"""Payment gateway API. Run: flask --app app run"""
from dataclasses import asdict
from pathlib import Path

from flask import Flask, request

from limiter.decorator import rate_limited
from limiter.policies import Gateway, UnknownName, now_ms


def create_app(data_dir=Path(__file__).parent / "data", clock=now_ms):
    app = Flask(__name__)
    gateway = app.extensions["gateway"] = Gateway.from_dir(data_dir, clock)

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

    return app


app = create_app()
