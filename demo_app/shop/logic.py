"""Business logic for the TechMart demo shop.

This file deliberately contains 20 planted bugs so AutoQA has something to find.
The answer key is in demo_app/eval/answer_key.json (the agents never read it).
Each docstring is the contract: it says what the function SHOULD do.
"""
import re
from datetime import datetime

PRODUCTS = [
    {"id": 1, "name": "Wireless Mouse", "price": 1500},
    {"id": 2, "name": "Mechanical Keyboard", "price": 6500},
    {"id": 3, "name": "USB-C Hub", "price": 3200},
    {"id": 4, "name": "Laptop Stand", "price": 2800},
]
COUPONS = {"SAVE10": 10, "EID25": 25}
ALLOWED_DOMAINS = {"example.com", "au.edu.pk", "gmail.com"}
SHIPPING = {"Islamabad": 200, "Rawalpindi": 200, "Lahore": 300, "Karachi": 400}
STANDARD_SHIPPING = 500
RATES = {"USD": 0.0036, "EUR": 0.0033, "GBP": 0.0028, "AED": 0.013}
GIFT_CARDS = {"GIFT500": 500, "GIFT1000": 1000}
STARS = ["★☆☆☆☆", "★★☆☆☆", "★★★☆☆", "★★★★☆", "★★★★★"]
REVIEWS = {1: [5, 4, 5], 2: [4], 3: [3, 4]}   # product 4 has no reviews yet


# ---------- catalogue ----------

def get_product(product_id):
    """Return the product with this id, or None."""
    return PRODUCTS[product_id]


def search_products(query):
    """Case-insensitive plain-text search on product names."""
    results = []
    for product in PRODUCTS:
        if re.search(query, product["name"], re.IGNORECASE):
            results.append(product)
    return results


def convert_price(price, currency):
    """Convert a PKR price to another currency code (e.g. 'usd'), rounded to 2 decimals.
    Unknown currency codes return None."""
    rate = RATES[currency.strip().upper()]
    return round(price * rate, 2)


def parse_page(raw):
    """Page number from the query string: an int >= 1. Missing or invalid values give 1."""
    page = int(raw)
    return max(page, 1)


# ---------- cart and checkout ----------

def parse_quantity(raw):
    """Turn the quantity form field into a positive int, or None if invalid."""
    qty = int(raw)
    if qty < 1:
        return None
    return qty


def cart_summary(items):
    """items is a list of {"product": ..., "qty": int}. The average is per item, 0 for an empty cart."""
    total = sum(i["product"]["price"] * i["qty"] for i in items)
    count = sum(i["qty"] for i in items)
    average = total / count
    return {"total": total, "count": count, "average": round(average)}


def apply_coupon(total, code):
    """Apply a coupon code to a total. Missing or unknown codes leave the total unchanged."""
    code = code.strip().upper()
    percent = COUPONS.get(code, 0)
    return round(total * (100 - percent) / 100)


def shipping_cost(city):
    """Shipping fee in Rs for a city (case-insensitive). Unknown cities pay STANDARD_SHIPPING."""
    return SHIPPING[city.strip().title()]


def parse_delivery_date(text):
    """Parse a YYYY-MM-DD delivery date. Empty or invalid text returns None."""
    return datetime.strptime(text.strip(), "%Y-%m-%d").date()


def gift_card_value(code):
    """Balance of a gift card code (case-insensitive), or 0 for unknown codes."""
    return GIFT_CARDS[code.strip().upper()]


# ---------- accounts ----------

def email_domain(email):
    """Return the lower-cased domain of an email address, or None if invalid."""
    return email.split("@")[1].lower()


def split_full_name(name):
    """Split a full name into (first, last). A single name gives (name, '');
    extra words go into last. Blank input gives ('', '')."""
    first, last = name.strip().split(" ")
    return first, last


def initials(name):
    """Initials of a name, e.g. 'Zoya Khalid' -> 'ZK'. Extra spaces are ignored; blank gives ''."""
    return "".join(part[0].upper() for part in name.split(" "))


def parse_age(raw):
    """Age as an int from 13 to 120, or None if invalid."""
    age = int(raw)
    if age < 13 or age > 120:
        return None
    return age


def normalize_phone(raw):
    """Pakistani mobile number as '03XXXXXXXXX', or None if invalid. Accepts '+92...' or '03...'."""
    raw = raw.strip().replace(" ", "").replace("-", "")
    if raw[0] == "+":
        raw = "0" + raw[3:]
    return raw if len(raw) == 11 and raw.isdigit() and raw.startswith("03") else None


# ---------- reviews ----------

def star_rating(rating):
    """Star string such as '★★★☆☆' for a rating from 1 to 5, or None if invalid."""
    return STARS[int(rating) - 1]


def review_headline(text):
    """First word of a review in capitals, used as its headline. Empty reviews give ''."""
    return text.split()[0].upper()


def average_rating(ratings):
    """Average of a list of ratings, rounded to 1 decimal. 0.0 when there are none."""
    return round(sum(ratings) / len(ratings), 1)


# ---------- internal API (not linked from any page) ----------

def format_order_note(note):
    """Clean up an optional delivery note: trimmed, first letter capitalised. Missing notes give ''."""
    note = note.strip()
    return note[:1].upper() + note[1:]


def parse_page_size(raw):
    """Page size for the products API: an int from 1 to 50. Missing or invalid values give 10."""
    size = int(raw)
    return min(max(size, 1), 50)
