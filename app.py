"""Payment gateway API. Run: flask --app app run"""
import json
import logging
import os
import re
from dataclasses import asdict
from pathlib import Path
from threading import BoundedSemaphore

from flask import Flask, Response, render_template, request

from limiter.decorator import rate_limited
from limiter.policies import Gateway, UnknownName, now_ms
from limiter.simulate import simulate, spread
from limiter.stream import stream
from limiter.traffic import ENDPOINT_REQUESTS, PATTERNS, Traffic

RESULTS = Path(__file__).parent / "bench" / "results.json"
MAX_STREAMS = 6  # open dashboards; each holds one server thread while connected


class _QuietAccessLog(logging.Filter):
    """The dev server logs one line per request, which floods the terminal under demo
    traffic. Drop the ordinary ones (1xx-4xx); keep startup messages and server errors."""

    def filter(self, record):
        return not re.search(r'" [1-4]\d\d ', record.getMessage())


logging.getLogger("werkzeug").addFilter(_QuietAccessLog())


def create_app(data_dir=Path(__file__).parent / "data", clock=now_ms):
    app = Flask(__name__)
    gateway = app.extensions["gateway"] = Gateway.from_dir(data_dir, clock)
    traffic = Traffic(on_change=lambda: gateway.events.poke())  # wake dashboards, no polling
    streams = BoundedSemaphore(MAX_STREAMS)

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

    @app.get("/")
    def dashboard():
        return render_template("index.html")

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

    @app.post("/admin/reset")
    def reset_demo():
        # Before a demo: stop all traffic, then seeded policies and tiers, fresh counters.
        stopped = traffic.stop()
        gateway.reset()
        return {"reset": True, "stopped_runs": stopped}

    @app.put("/admin/shadow")
    def set_shadow_mode():
        enabled = body().get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false")
        gateway.set_shadow_mode(enabled)
        return {"enabled": enabled}

    # --- Live view: what the dashboard reads ----------------------------------------------
    @app.get("/api/stream")
    def live_stream():
        # One long-lived connection per dashboard; the server pushes only when something
        # changes (limiter/stream.py). Capped, so open tabs can't use up every thread.
        if not streams.acquire(blocking=False):
            return {"error": f"at most {MAX_STREAMS} dashboards can be open at once"}, 503
        after = request.headers.get("Last-Event-ID", 0, type=int)  # resume after a reconnect
        response = Response(stream(gateway, traffic, after), mimetype="text/event-stream",
                            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        response.call_on_close(streams.release)  # runs however the connection ends
        return response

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
        return {"runs": traffic.runs(), "patterns": patterns, "endpoints": ENDPOINT_REQUESTS}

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

    # --- Benchmark: the required boundary burst, run now, plus the saved full results ----
    def boundary_burst():
        times = spread(9_500, 10_000, 30) + spread(10_000, 10_500, 30)
        return {"limit": 5, "window_ms": 10_000, "requests": len(times), "rows": simulate(times, 5, 10_000)}

    def saved_results():
        return json.loads(RESULTS.read_text()) if RESULTS.exists() else None

    @app.get("/api/benchmark")
    def benchmark():
        return {"boundary": boundary_burst(), "saved": saved_results()}

    @app.get("/slide")
    def slide():
        # The one expo slide. Every number comes from the benchmark code or results.json.
        boundary, saved = boundary_burst(), saved_results()
        by_name = {r["name"]: r for r in boundary["rows"]}
        perf, status, live = saved["perf"], saved["simulated"]["status_bursts"], saved["live"]
        ours = ["Fixed Window", "Sliding Window Counter", "Token Bucket"]
        memory = [perf["bytes_per_client"][f"{n}, limit 5"] for n in ours]
        served = {n.split(",")[0]: k * 100 // status["requests"] for n, k in status["served"].items()}
        fixed_runs = live["excess_per_run"]["fixed_window"]
        return render_template(
            "slide.html", boundary=boundary, rows=boundary["rows"],
            fixed=by_name["Fixed Window"], sliding=by_name["Sliding Window Counter"],
            token_served=served["Token Bucket"], window_served=served["Fixed Window"],
            us_per_decision=f"{sum(perf['ns_per_decision'][n] for n in ours) / 3000:.1f}",
            bytes_low=min(memory), bytes_high=max(memory),
            log_bytes=f"{perf['bytes_per_client']['Sliding Log (reference), limit 100']:,}",
            live={"fixed": int(live["median_excess"]["fixed_window"] * 100 / live["limit"]),
                  "over": sum(1 for e in fixed_runs if e > 0), "runs": live["runs"],
                  "ours": int(max(live["median_excess"]["sliding_window"], live["median_excess"]["token_bucket"]) * 100 / live["limit"])})

    return app


app = create_app()
