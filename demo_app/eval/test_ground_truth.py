"""Ground truth: one test per planted bug, checking the behaviour each docstring promises.
Used only by `autoqa eval` to score fixes. The agents never see this file."""
from shop import logic as L


def test_get_product():
    assert L.get_product(1)["name"] == "Wireless Mouse" and L.get_product(4)["name"] == "Laptop Stand"
    assert L.get_product(99) is None and L.get_product(0) is None

def test_search_products():
    assert L.search_products("(") == [] and L.search_products("[") == [] and L.search_products("*") == []
    assert [p["id"] for p in L.search_products("HUB")] == [3]

def test_convert_price():
    assert L.convert_price(1000, "abc") is None and L.convert_price(1000, " usd ") == 3.6

def test_parse_page():
    assert L.parse_page("abc") == 1 and L.parse_page("") == 1 and L.parse_page(None) == 1
    assert L.parse_page("-3") == 1 and L.parse_page("4") == 4

def test_parse_quantity():
    assert all(L.parse_quantity(x) is None for x in ["", "abc", "-1", "0", None])
    assert L.parse_quantity("3") == 3

def test_cart_summary():
    assert L.cart_summary([]) == {"total": 0, "count": 0, "average": 0}
    assert L.cart_summary([{"product": L.PRODUCTS[0], "qty": 2}])["average"] == 1500

def test_apply_coupon():
    assert L.apply_coupon(1000, None) == 1000 and L.apply_coupon(1000, "") == 1000
    assert L.apply_coupon(1000, "  ") == 1000 and L.apply_coupon(1000, " save10 ") == 900

def test_shipping_cost():
    assert L.shipping_cost("abc") == L.STANDARD_SHIPPING and L.shipping_cost("") == L.STANDARD_SHIPPING
    assert L.shipping_cost(" karachi ") == 400

def test_parse_delivery_date():
    assert L.parse_delivery_date("") is None and L.parse_delivery_date("31/12/2026") is None
    assert L.parse_delivery_date("2026-12-31").month == 12

def test_gift_card_value():
    assert L.gift_card_value("abc") == 0 and L.gift_card_value(" gift1000 ") == 1000

def test_email_domain():
    assert all(L.email_domain(x) is None for x in ["", "abc", "a@", "@b.com", "a@b@c"])
    assert L.email_domain("Z@AU.edu.pk") == "au.edu.pk"

def test_split_full_name():
    assert L.split_full_name("Zoya") == ("Zoya", "") and L.split_full_name("") == ("", "")
    assert L.split_full_name("Zoya Khalid Khan") == ("Zoya", "Khalid Khan")
    assert L.split_full_name(" Zoya  Khalid ") == ("Zoya", "Khalid")

def test_initials():
    assert L.initials("") == "" and L.initials("   ") == "" and L.initials("zoya  khalid") == "ZK"

def test_parse_age():
    assert all(L.parse_age(x) is None for x in ["", "abc", "12", "121", None])
    assert L.parse_age(" 30 ") == 30

def test_normalize_phone():
    assert L.normalize_phone("") is None and L.normalize_phone("   ") is None and L.normalize_phone("+") is None
    assert L.normalize_phone("0300-1234567") == "03001234567"

def test_star_rating():
    assert all(L.star_rating(x) is None for x in ["0", "6", "999", "-1", "abc", ""])
    assert L.star_rating("5") == "★★★★★"

def test_review_headline():
    assert L.review_headline("") == "" and L.review_headline("   ") == ""
    assert L.review_headline("nice one") == "NICE"

def test_average_rating():
    assert L.average_rating([]) == 0.0 and L.average_rating([3, 4]) == 3.5

def test_format_order_note():
    assert L.format_order_note(None) == "" and L.format_order_note("  ring bell ") == "Ring bell"

def test_parse_page_size():
    assert L.parse_page_size(None) == 10 and L.parse_page_size("abc") == 10
    assert L.parse_page_size("500") == 50 and L.parse_page_size("5") == 5
