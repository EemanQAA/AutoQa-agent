"""The team's existing test suite: happy paths only (which is why the bugs slipped through)."""
from shop import logic
from shop.app import app


def test_search_finds_mouse():
    assert [p["name"] for p in logic.search_products("mouse")] == ["Wireless Mouse"]


def test_coupon_discount():
    assert logic.apply_coupon(1000, "SAVE10") == 900
    assert logic.apply_coupon(1000, "nope") == 1000


def test_quantity():
    assert logic.parse_quantity("2") == 2
    assert logic.parse_quantity("0") is None


def test_email_domain():
    assert logic.email_domain("Zoya@Example.com") == "example.com"


def test_cart_summary():
    items = [{"product": logic.PRODUCTS[0], "qty": 2}]
    assert logic.cart_summary(items)["total"] == 3000


def test_shipping_and_gift_card():
    assert logic.shipping_cost("lahore") == 300
    assert logic.gift_card_value("gift500") == 500


def test_delivery_date():
    assert logic.parse_delivery_date("2026-12-31").day == 31


def test_currency():
    assert logic.convert_price(1000, "usd") == 3.6


def test_profile_helpers():
    assert logic.split_full_name("Zoya Khalid") == ("Zoya", "Khalid")
    assert logic.initials("Zoya Khalid") == "ZK"
    assert logic.parse_age("22") == 22
    assert logic.normalize_phone("+923001234567") == "03001234567"


def test_reviews():
    assert logic.star_rating("4") == "★★★★☆"
    assert logic.review_headline("great mouse") == "GREAT"
    assert logic.average_rating([4, 5]) == 4.5


def test_pages_and_api_helpers():
    assert logic.parse_page("3") == 3
    assert logic.parse_page_size("20") == 20
    assert logic.format_order_note(" leave at door") == "Leave at door"


def test_home_page():
    assert app.test_client().get("/").status_code == 200
