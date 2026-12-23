"""Knowledge for the OFFLINE fix brain (demo without an API key), for the bundled demo shop only.

With a real LLM none of this is used: the model reads the code and works it out itself.
Offline, the scripted brain still really runs every step (reads the file, runs the
reproduction, runs the tests, submits to the Verifier), but its hypotheses, tests and
patches come from here. Three entries deliberately contain a mistake so the demo shows
the safety net working:
  apply_coupon     first hypothesis is wrong, and the reproduction disproves it
  search_products  first patch is incomplete, and the agent's own test run catches it
  parse_quantity   first test is too weak, and the Verifier rejects it
"""

def _t(fn, body):
    return f"from shop.logic import {fn}\n\n\n{body.strip()}\n"


DATA = {
    "get_product": {
        "hypotheses": [{"text": "Product ids start at 1 but the id is used as a 0-based list index, so id 4 reads past the end (and ids 1-3 show the wrong product).",
                        "repro": "from shop.logic import get_product\nprint(get_product(1)['name'])\nprint(get_product(4))"}],
        "root_cause": "get_product indexes PRODUCTS with a 1-based id.",
        "fix_summary": "Look the product up by its id field and return None if there is none.",
        "bug_pattern": "using an id as a list index (off-by-one)",
        "patches": ['''def get_product(product_id):
    """Return the product with this id, or None."""
    return next((p for p in PRODUCTS if p["id"] == product_id), None)'''],
        "tests": [_t("get_product", '''
def test_ids_match_products():
    assert get_product(1)["name"] == "Wireless Mouse"
    assert get_product(4)["name"] == "Laptop Stand"


def test_unknown_id_is_none():
    assert get_product(99) is None''')],
    },
    "search_products": {
        "hypotheses": [{"text": "The search text is compiled as a regular expression, so '(' is an invalid pattern.",
                        "repro": "from shop.logic import search_products\nprint(search_products('('))"}],
        "root_cause": "search_products passes user input to re.search as a pattern.",
        "fix_summary": "Use a plain case-insensitive substring match instead of a regex.",
        "bug_pattern": "user input used as a regex pattern",
        "patches": ['''def search_products(query):
    """Case-insensitive plain-text search on product names."""
    query = query.replace("(", "").replace(")", "")
    results = []
    for product in PRODUCTS:
        if re.search(query, product["name"], re.IGNORECASE):
            results.append(product)
    return results''', '''def search_products(query):
    """Case-insensitive plain-text search on product names."""
    needle = query.strip().lower()
    return [p for p in PRODUCTS if needle in p["name"].lower()]'''],
        "tests": [_t("search_products", '''
def test_regex_characters_are_plain_text():
    for text in ["(", "[", "*", "+", "?"]:
        assert search_products(text) == []


def test_normal_search_still_works():
    assert [p["name"] for p in search_products("hub")] == ["USB-C Hub"]''')],
    },
    "convert_price": {
        "hypotheses": [{"text": "RATES[...] raises KeyError for a currency code that is not in the table, but unknown codes should give None.",
                        "repro": "from shop.logic import convert_price\nprint(convert_price(1000, 'abc'))"}],
        "root_cause": "convert_price indexes RATES directly instead of handling unknown codes.",
        "fix_summary": "Use RATES.get and return None for unknown codes.",
        "bug_pattern": "dict lookup on user input without a default",
        "patches": ['''def convert_price(price, currency):
    """Convert a PKR price to another currency code (e.g. 'usd'), rounded to 2 decimals.
    Unknown currency codes return None."""
    rate = RATES.get((currency or "").strip().upper())
    if rate is None:
        return None
    return round(price * rate, 2)'''],
        "tests": [_t("convert_price", '''
def test_unknown_currency_is_none():
    assert convert_price(1000, "abc") is None
    assert convert_price(1000, "") is None


def test_known_currency():
    assert convert_price(1000, " usd ") == 3.6''')],
    },
    "parse_page": {
        "hypotheses": [{"text": "int() raises ValueError for text like 'abc' or an empty box; the contract says invalid pages give 1.",
                        "repro": "from shop.logic import parse_page\nprint(parse_page('abc'))"}],
        "root_cause": "parse_page calls int() on the raw query value without handling bad input.",
        "fix_summary": "Fall back to page 1 when the value is missing or not a number.",
        "bug_pattern": "unguarded int() on user input",
        "patches": ['''def parse_page(raw):
    """Page number from the query string: an int >= 1. Missing or invalid values give 1."""
    try:
        page = int(str(raw).strip())
    except (TypeError, ValueError):
        return 1
    return max(page, 1)'''],
        "tests": [_t("parse_page", '''
def test_bad_page_values_give_1():
    for raw in ["abc", "", None, "-2"]:
        assert parse_page(raw) == 1


def test_valid_page():
    assert parse_page("3") == 3''')],
    },
    "parse_quantity": {
        "hypotheses": [{"text": "int() raises ValueError on non-numeric text such as '' or 'abc', but invalid input should give None.",
                        "repro": "from shop.logic import parse_quantity\nprint(parse_quantity('abc'))"}],
        "root_cause": "parse_quantity calls int(raw) without catching bad input.",
        "fix_summary": "Catch ValueError/TypeError and return None.",
        "bug_pattern": "unguarded int() on user input",
        "patches": ['''def parse_quantity(raw):
    """Turn the quantity form field into a positive int, or None if invalid."""
    try:
        qty = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if qty < 1:
        return None
    return qty'''],
        "tests": [_t("parse_quantity", '''
def test_valid_quantity():
    assert parse_quantity("3") == 3'''), _t("parse_quantity", '''
def test_non_numeric_quantity_is_none():
    for raw in ["", "abc", "(", "1.5", None]:
        assert parse_quantity(raw) is None


def test_valid_quantity():
    assert parse_quantity(" 3 ") == 3''')],
    },
    "cart_summary": {
        "hypotheses": [{"text": "With an empty cart the item count is 0, so total / count divides by zero.",
                        "repro": "from shop.logic import cart_summary\nprint(cart_summary([]))"}],
        "root_cause": "cart_summary divides by the item count without checking for zero.",
        "fix_summary": "Use an average of 0 when the cart is empty.",
        "bug_pattern": "division without a zero check",
        "patches": ['''def cart_summary(items):
    """items is a list of {"product": ..., "qty": int}. The average is per item, 0 for an empty cart."""
    total = sum(i["product"]["price"] * i["qty"] for i in items)
    count = sum(i["qty"] for i in items)
    average = total / count if count else 0
    return {"total": total, "count": count, "average": round(average)}'''],
        "tests": [_t("cart_summary", '''
def test_empty_cart():
    assert cart_summary([]) == {"total": 0, "count": 0, "average": 0}''')],
    },
    "apply_coupon": {
        "hypotheses": [
            {"text": "Maybe a coupon made only of spaces breaks .upper() after strip().",
             "repro": "from shop.logic import apply_coupon\nprint(apply_coupon(1000, '   '))"},
            {"text": "The route turns an empty coupon box into None, and None has no .strip().",
             "repro": "from shop.logic import apply_coupon\nprint(apply_coupon(1000, None))"},
        ],
        "root_cause": "apply_coupon calls code.strip() when the route passes None for an empty coupon box.",
        "fix_summary": "Treat a missing or blank coupon as no discount.",
        "bug_pattern": "missing None check on an optional form field",
        "patches": ['''def apply_coupon(total, code):
    """Apply a coupon code to a total. Missing or unknown codes leave the total unchanged."""
    if not code or not code.strip():
        return total
    percent = COUPONS.get(code.strip().upper(), 0)
    return round(total * (100 - percent) / 100)'''],
        "tests": [_t("apply_coupon", '''
def test_missing_coupon_means_no_discount():
    assert apply_coupon(1000, None) == 1000
    assert apply_coupon(1000, "") == 1000


def test_real_coupon_still_works():
    assert apply_coupon(1000, " save10 ") == 900''')],
    },
    "shipping_cost": {
        "hypotheses": [{"text": "SHIPPING[...] raises KeyError for a city that is not in the table; unknown cities should pay the standard fee.",
                        "repro": "from shop.logic import shipping_cost\nprint(shipping_cost('abc'))"}],
        "root_cause": "shipping_cost indexes SHIPPING directly instead of falling back to STANDARD_SHIPPING.",
        "fix_summary": "Use SHIPPING.get with STANDARD_SHIPPING as the default.",
        "bug_pattern": "dict lookup on user input without a default",
        "patches": ['''def shipping_cost(city):
    """Shipping fee in Rs for a city (case-insensitive). Unknown cities pay STANDARD_SHIPPING."""
    return SHIPPING.get((city or "").strip().title(), STANDARD_SHIPPING)'''],
        "tests": [_t("shipping_cost", '''
from shop.logic import STANDARD_SHIPPING


def test_unknown_city_pays_standard():
    assert shipping_cost("abc") == STANDARD_SHIPPING


def test_known_city():
    assert shipping_cost(" karachi ") == 400''')],
    },
    "parse_delivery_date": {
        "hypotheses": [{"text": "strptime raises ValueError for an empty or badly formatted date; the contract says return None.",
                        "repro": "from shop.logic import parse_delivery_date\nprint(parse_delivery_date(''))"}],
        "root_cause": "parse_delivery_date does not handle empty or invalid text.",
        "fix_summary": "Return None when the text is empty or does not parse.",
        "bug_pattern": "unguarded parsing of user input",
        "patches": ['''def parse_delivery_date(text):
    """Parse a YYYY-MM-DD delivery date. Empty or invalid text returns None."""
    try:
        return datetime.strptime((text or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None'''],
        "tests": [_t("parse_delivery_date", '''
def test_bad_dates_are_none():
    assert parse_delivery_date("") is None
    assert parse_delivery_date("31/12/2026") is None


def test_valid_date():
    assert parse_delivery_date("2026-12-31").day == 31''')],
    },
    "gift_card_value": {
        "hypotheses": [{"text": "GIFT_CARDS[...] raises KeyError for an unknown code; it should be worth 0.",
                        "repro": "from shop.logic import gift_card_value\nprint(gift_card_value('abc'))"}],
        "root_cause": "gift_card_value indexes GIFT_CARDS directly.",
        "fix_summary": "Use GIFT_CARDS.get with a default of 0.",
        "bug_pattern": "dict lookup on user input without a default",
        "patches": ['''def gift_card_value(code):
    """Balance of a gift card code (case-insensitive), or 0 for unknown codes."""
    return GIFT_CARDS.get((code or "").strip().upper(), 0)'''],
        "tests": [_t("gift_card_value", '''
def test_unknown_gift_card_is_zero():
    assert gift_card_value("abc") == 0


def test_known_gift_card():
    assert gift_card_value(" gift1000 ") == 1000''')],
    },
    "email_domain": {
        "hypotheses": [{"text": "An email without '@' splits into one part, so split('@')[1] is out of range.",
                        "repro": "from shop.logic import email_domain\nprint(email_domain('abc'))"}],
        "root_cause": "email_domain indexes [1] without checking that an '@' exists.",
        "fix_summary": "Return None unless there is exactly one '@' with text on both sides.",
        "bug_pattern": "indexing split() output without checking its length",
        "patches": ['''def email_domain(email):
    """Return the lower-cased domain of an email address, or None if invalid."""
    if not email or email.count("@") != 1:
        return None
    local, domain = email.strip().split("@")
    if not local or not domain:
        return None
    return domain.lower()'''],
        "tests": [_t("email_domain", '''
def test_invalid_emails_are_none():
    for email in ["", "abc", "a@", "@b.com", "a@b@c"]:
        assert email_domain(email) is None


def test_valid_email():
    assert email_domain("Zoya@AU.edu.pk") == "au.edu.pk"''')],
    },
    "split_full_name": {
        "hypotheses": [{"text": "Unpacking split(' ') into exactly two names fails for one word, three words or a blank name.",
                        "repro": "from shop.logic import split_full_name\nprint(split_full_name('Zoya'))"}],
        "root_cause": "split_full_name assumes split(' ') always gives exactly two parts.",
        "fix_summary": "Split on any whitespace; first word is first name, the rest is the last name.",
        "bug_pattern": "unpacking split() output into a fixed number of parts",
        "patches": ['''def split_full_name(name):
    """Split a full name into (first, last). A single name gives (name, '');
    extra words go into last. Blank input gives ('', '')."""
    parts = (name or "").split()
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:])'''],
        "tests": [_t("split_full_name", '''
def test_one_or_three_words():
    assert split_full_name("Zoya") == ("Zoya", "")
    assert split_full_name("Zoya Khalid Khan") == ("Zoya", "Khalid Khan")
    assert split_full_name("") == ("", "")''')],
    },
    "initials": {
        "hypotheses": [{"text": "split(' ') produces empty strings for blank names or double spaces, and ''[0] raises IndexError.",
                        "repro": "from shop.logic import initials\nprint(initials(''))"}],
        "root_cause": "initials takes part[0] of parts that can be empty.",
        "fix_summary": "Split on any whitespace so empty parts never appear.",
        "bug_pattern": "indexing a possibly empty string",
        "patches": ['''def initials(name):
    """Initials of a name, e.g. 'Zoya Khalid' -> 'ZK'. Extra spaces are ignored; blank gives ''."""
    return "".join(part[0].upper() for part in (name or "").split())'''],
        "tests": [_t("initials", '''
def test_blank_and_double_spaces():
    assert initials("") == ""
    assert initials("zoya  khalid") == "ZK"''')],
    },
    "parse_age": {
        "hypotheses": [{"text": "int() raises ValueError for 'abc' or an empty box; invalid ages should be None.",
                        "repro": "from shop.logic import parse_age\nprint(parse_age('abc'))"}],
        "root_cause": "parse_age calls int(raw) without handling bad input.",
        "fix_summary": "Return None when the age is not a number.",
        "bug_pattern": "unguarded int() on user input",
        "patches": ['''def parse_age(raw):
    """Age as an int from 13 to 120, or None if invalid."""
    try:
        age = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if age < 13 or age > 120:
        return None
    return age'''],
        "tests": [_t("parse_age", '''
def test_bad_ages_are_none():
    for raw in ["", "abc", "12", None]:
        assert parse_age(raw) is None


def test_valid_age():
    assert parse_age("30") == 30''')],
    },
    "normalize_phone": {
        "hypotheses": [{"text": "raw[0] raises IndexError when the phone box is empty.",
                        "repro": "from shop.logic import normalize_phone\nprint(normalize_phone(''))"}],
        "root_cause": "normalize_phone reads raw[0] before checking the string is non-empty.",
        "fix_summary": "Return None for an empty number before looking at its first character.",
        "bug_pattern": "indexing a possibly empty string",
        "patches": ['''def normalize_phone(raw):
    """Pakistani mobile number as '03XXXXXXXXX', or None if invalid. Accepts '+92...' or '03...'."""
    raw = (raw or "").strip().replace(" ", "").replace("-", "")
    if not raw:
        return None
    if raw.startswith("+"):
        raw = "0" + raw[3:]
    return raw if len(raw) == 11 and raw.isdigit() and raw.startswith("03") else None'''],
        "tests": [_t("normalize_phone", '''
def test_empty_phone_is_none():
    assert normalize_phone("") is None
    assert normalize_phone("+") is None


def test_valid_phone():
    assert normalize_phone("+923001234567") == "03001234567"''')],
    },
    "star_rating": {
        "hypotheses": [{"text": "STARS[int(rating) - 1] crashes above 5 or on text, and 0 silently wraps to the last item (5 stars).",
                        "repro": "from shop.logic import star_rating\nprint(repr(star_rating('0')))\nprint(star_rating('999'))"}],
        "root_cause": "star_rating indexes STARS without checking the rating is 1-5.",
        "fix_summary": "Validate the rating is an int from 1 to 5, otherwise return None.",
        "bug_pattern": "list index from user input without a range check",
        "patches": ['''def star_rating(rating):
    """Star string such as '★★★☆☆' for a rating from 1 to 5, or None if invalid."""
    try:
        value = int(str(rating).strip())
    except (TypeError, ValueError):
        return None
    if not 1 <= value <= 5:
        return None
    return STARS[value - 1]'''],
        "tests": [_t("star_rating", '''
def test_out_of_range_ratings_are_none():
    for raw in ["0", "6", "999", "abc", ""]:
        assert star_rating(raw) is None


def test_valid_rating():
    assert star_rating("5") == "★★★★★"''')],
    },
    "review_headline": {
        "hypotheses": [{"text": "split() of an empty or blank review is an empty list, so [0] raises IndexError.",
                        "repro": "from shop.logic import review_headline\nprint(review_headline(''))"}],
        "root_cause": "review_headline takes the first word without checking there is one.",
        "fix_summary": "Return '' when the review has no words.",
        "bug_pattern": "indexing split() output without checking its length",
        "patches": ['''def review_headline(text):
    """First word of a review in capitals, used as its headline. Empty reviews give ''."""
    words = (text or "").split()
    return words[0].upper() if words else ""'''],
        "tests": [_t("review_headline", '''
def test_empty_review():
    assert review_headline("") == ""
    assert review_headline("   ") == ""


def test_headline():
    assert review_headline("nice one") == "NICE"''')],
    },
    "average_rating": {
        "hypotheses": [{"text": "With no ratings, sum / len divides by zero; the contract says 0.0.",
                        "repro": "from shop.logic import average_rating\nprint(average_rating([]))"}],
        "root_cause": "average_rating divides by len(ratings) without checking for an empty list.",
        "fix_summary": "Return 0.0 when there are no ratings.",
        "bug_pattern": "division without a zero check",
        "patches": ['''def average_rating(ratings):
    """Average of a list of ratings, rounded to 1 decimal. 0.0 when there are none."""
    if not ratings:
        return 0.0
    return round(sum(ratings) / len(ratings), 1)'''],
        "tests": [_t("average_rating", '''
def test_no_ratings():
    assert average_rating([]) == 0.0


def test_average():
    assert average_rating([3, 4]) == 3.5''')],
    },
    "format_order_note": {
        "hypotheses": [{"text": "A missing note arrives as None, and None has no .strip().",
                        "repro": "from shop.logic import format_order_note\nprint(format_order_note(None))"}],
        "root_cause": "format_order_note calls note.strip() on None.",
        "fix_summary": "Treat a missing note as ''.",
        "bug_pattern": "missing None check on an optional field",
        "patches": ['''def format_order_note(note):
    """Clean up an optional delivery note: trimmed, first letter capitalised. Missing notes give ''."""
    note = (note or "").strip()
    return note[:1].upper() + note[1:]'''],
        "tests": [_t("format_order_note", '''
def test_missing_note():
    assert format_order_note(None) == ""


def test_note_is_cleaned():
    assert format_order_note("  ring bell ") == "Ring bell"''')],
    },
    "parse_page_size": {
        "hypotheses": [{"text": "int(None) raises TypeError when size is missing, and int('abc') raises ValueError; both should give 10.",
                        "repro": "from shop.logic import parse_page_size\nprint(parse_page_size(None))"}],
        "root_cause": "parse_page_size calls int(raw) without a default.",
        "fix_summary": "Default to 10 for missing or invalid sizes, then clamp to 1-50.",
        "bug_pattern": "unguarded int() on user input",
        "patches": ['''def parse_page_size(raw):
    """Page size for the products API: an int from 1 to 50. Missing or invalid values give 10."""
    try:
        size = int(str(raw).strip())
    except (TypeError, ValueError):
        return 10
    return min(max(size, 1), 50)'''],
        "tests": [_t("parse_page_size", '''
def test_missing_or_bad_size():
    assert parse_page_size(None) == 10
    assert parse_page_size("abc") == 10


def test_size_is_clamped():
    assert parse_page_size("500") == 50''')],
    },
}
