"""Demo shop web app (Flask) used as the AutoQA target.

Every request carries a request ID (from the X-Request-ID header, or a new one).
The ID is written into logs/app.log with each request and with the full traceback
of any crash. That is what lets AutoQA link a browser click to a line of code.
"""
import argparse
import logging
import os
import traceback
import uuid

from flask import Flask, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException

from shop import logic

app = Flask(__name__)
app.secret_key = os.environ.get("SHOP_SECRET", "dev-only-secret")

LOG_FILE = os.environ.get("SHOP_LOG_FILE", os.path.join("logs", "app.log"))
os.makedirs(os.path.dirname(LOG_FILE) or ".", exist_ok=True)
logger = logging.getLogger("shop")
logger.setLevel(logging.INFO)
_handler = logging.FileHandler(LOG_FILE)
_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logger.addHandler(_handler)


# ---------- request-ID logging middleware ----------

@app.before_request
def assign_request_id():
    g.request_id = request.headers.get("X-Request-ID") or f"req-{uuid.uuid4().hex[:8]}"


@app.after_request
def log_request(response):
    if not request.path.startswith("/static"):
        logger.info("[%s] %s %s %s", g.request_id, request.method, request.path, response.status_code)
    response.headers["X-Request-ID"] = g.request_id
    return response


@app.errorhandler(Exception)
def log_crash(exc):
    if isinstance(exc, HTTPException):  # 404, 405 etc. are not crashes
        return exc
    rid = getattr(g, "request_id", "req-unknown")
    logger.error("[%s] %s %s -> %s: %s", rid, request.method, request.path, type(exc).__name__, exc)
    for line in traceback.format_exc().rstrip().splitlines():
        logger.error("[%s] | %s", rid, line)
    return render_template("error.html", request_id=rid), 500


# ---------- helpers ----------

def current_cart():
    items = []
    for entry in session.get("cart", []):
        product = next((p for p in logic.PRODUCTS if p["id"] == entry["id"]), None)
        if product:
            items.append({"product": product, "qty": entry["qty"]})
    return items


# ---------- routes ----------

@app.route("/")
def home():
    return render_template("home.html", products=logic.PRODUCTS, user=session.get("user"))


@app.route("/product/<int:product_id>")
def product(product_id):
    item = logic.get_product(product_id)
    if item is None:
        return render_template("message.html", title="Not found", message="No such product."), 404
    return render_template("product.html", product=item)


@app.route("/price")
def price():
    item = next((p for p in logic.PRODUCTS if p["id"] == int(request.args.get("product_id", "1"))), None)
    currency = request.args.get("currency", "USD")
    converted = logic.convert_price(item["price"], currency)
    if converted is None:
        return render_template("message.html", title="Unknown currency",
                               message="Try USD, EUR, GBP or AED."), 400
    return render_template("message.html", title=item["name"],
                           message=f"Rs {item['price']} is about {converted} {currency.strip().upper()}.")


@app.route("/search")
def search():
    query = request.args.get("q", "")
    results = logic.search_products(query) if query else []
    return render_template("search.html", query=query, results=results)


@app.route("/cart/add", methods=["POST"])
def add_to_cart():
    product_id = int(request.form.get("product_id", "0"))
    qty = logic.parse_quantity(request.form.get("qty", ""))
    if not qty:
        return render_template("message.html", title="Invalid quantity",
                               message="Quantity must be a whole number of at least 1."), 400
    cart = session.get("cart", [])
    cart.append({"id": product_id, "qty": qty})
    session["cart"] = cart
    return redirect(url_for("view_cart"))


@app.route("/cart")
def view_cart():
    return render_template("cart.html", items=current_cart())


@app.route("/checkout", methods=["GET", "POST"])
def checkout():
    if request.method == "GET":
        return render_template("checkout.html", items=current_cart())
    summary = logic.cart_summary(current_cart())
    total = logic.apply_coupon(summary["total"], request.form.get("coupon") or None)
    total += logic.shipping_cost(request.form.get("city", ""))
    when = logic.parse_delivery_date(request.form.get("delivery_date", ""))
    gift = request.form.get("gift_card", "")
    if gift:
        total = max(total - logic.gift_card_value(gift), 0)
    session["cart"] = []
    when_text = when.strftime("%d %b %Y") if when else "standard delivery"
    return render_template("message.html", title="Order placed",
                           message=f"Paid Rs {total} for {summary['count']} item(s), {when_text}.")


@app.route("/orders")
def orders():
    page = logic.parse_page(request.args.get("page", "1"))
    return render_template("orders.html", page=page)


@app.route("/review", methods=["POST"])
def review():
    stars = logic.star_rating(request.form.get("rating", ""))
    if stars is None:
        return render_template("message.html", title="Invalid rating", message="Rate from 1 to 5."), 400
    headline = logic.review_headline(request.form.get("text", "")) or "REVIEW"
    return render_template("message.html", title=f"{headline} {stars}", message="Thanks for your review!")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")
    email = request.form.get("email", "")
    domain = logic.email_domain(email)
    if domain is None or domain not in logic.ALLOWED_DOMAINS:
        return render_template("message.html", title="Login failed",
                               message="Use an email from an allowed domain."), 400
    session["user"] = email
    return redirect(url_for("home"))


@app.route("/profile", methods=["GET", "POST"])
def profile():
    if request.method == "GET":
        return render_template("profile.html")
    first, last = logic.split_full_name(request.form.get("full_name", ""))
    badge = logic.initials(request.form.get("display_name", ""))
    age = logic.parse_age(request.form.get("age", ""))
    phone = logic.normalize_phone(request.form.get("phone", ""))
    if age is None or phone is None:
        return render_template("message.html", title="Check your details",
                               message="Age must be 13-120 and the phone a Pakistani mobile number."), 400
    return render_template("message.html", title=f"Saved, {first} ({badge})",
                           message=f"Age {age}, phone {phone}.")


# Internal JSON API used by the mobile app. Not linked from any page.

@app.route("/api/order-note", methods=["POST"])
def api_order_note():
    data = request.get_json(silent=True) or {}
    return jsonify({"note": logic.format_order_note(data.get("note"))})


@app.route("/api/rating-summary")
def api_rating_summary():
    pid = int(request.args.get("product_id", "1"))
    return jsonify({"product_id": pid, "average": logic.average_rating(logic.REVIEWS.get(pid, []))})


@app.route("/api/products")
def api_products():
    size = logic.parse_page_size(request.args.get("size"))
    return jsonify({"size": size, "products": logic.PRODUCTS[:size]})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()
    app.run(host="127.0.0.1", port=args.port, debug=False)
