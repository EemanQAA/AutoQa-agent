"""TechMart Lite: a single-page app (JavaScript + JSON API) used to test AutoQA on modern sites.

No <form> tags, navigation by buttons, everything through fetch(). Planted bugs:
  1. search:  /api/search?q=(         -> regex error (500)
  2. signup:  age 'abc'               -> int() ValueError (500)
  3. signup:  email without '@'       -> IndexError (500)
  4. account: address without a comma -> IndexError (500)   (only reachable when logged in)
The contact form has a CAPTCHA widget, which AutoQA must detect and skip.
"""
import argparse
import logging
import os
import re
import traceback
import uuid

from flask import Flask, g, jsonify, request, send_from_directory, session
from werkzeug.exceptions import HTTPException

app = Flask(__name__, static_folder="static")
app.secret_key = "dev-only"
LOG_FILE = os.environ.get("SPA_LOG_FILE", os.path.join("logs", "app.log"))
os.makedirs(os.path.dirname(LOG_FILE) or ".", exist_ok=True)
log = logging.getLogger("spa")
log.setLevel(logging.INFO)
_h = logging.FileHandler(LOG_FILE, encoding="utf-8")
_h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(_h)

PRODUCTS = ["Wireless Mouse", "Mechanical Keyboard", "USB-C Hub", "Laptop Stand"]
USERS = {"tester@example.com": "Secret123!"}


@app.before_request
def rid():
    g.rid = request.headers.get("X-Request-ID") or f"req-{uuid.uuid4().hex[:8]}"


@app.after_request
def after(resp):
    log.info("[%s] %s %s %s", g.rid, request.method, request.path, resp.status_code)
    resp.headers["X-Request-ID"] = g.rid
    return resp


@app.errorhandler(Exception)
def crash(exc):
    if isinstance(exc, HTTPException):
        return exc
    log.error("[%s] %s %s -> %s: %s", g.rid, request.method, request.path, type(exc).__name__, exc)
    for line in traceback.format_exc().rstrip().splitlines():
        log.error("[%s] | %s", g.rid, line)
    return jsonify({"error": "server error", "request_id": g.rid}), 500


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/search")
def search():
    q = request.args.get("q", "")
    return jsonify([p for p in PRODUCTS if re.search(q, p, re.I)])


@app.route("/api/signup", methods=["POST"])
def signup():
    data = request.get_json(force=True)
    age = int(data.get("age", ""))
    domain = data.get("email", "").split("@")[1]
    return jsonify({"ok": True, "message": f"Welcome! ({domain}, age {age})"})


@app.route("/api/login", methods=["POST"])
def login():
    data = request.get_json(force=True)
    if USERS.get(data.get("email")) == data.get("password"):
        session["user"] = data["email"]
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Wrong email or password"}), 401


@app.route("/api/me")
def me():
    return jsonify({"user": session.get("user")})


@app.route("/api/address", methods=["POST"])
def address():
    if not session.get("user"):
        return jsonify({"error": "log in first"}), 401
    text = request.get_json(force=True).get("address", "")
    city = text.split(",")[1].strip()
    return jsonify({"ok": True, "message": f"Saved. Delivering to {city}."})


@app.route("/api/contact", methods=["POST"])
def contact():
    return jsonify({"ok": True})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5050)
    app.run(host="127.0.0.1", port=ap.parse_args().port)
