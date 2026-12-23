from spa.app import app


def test_home():
    assert app.test_client().get("/").status_code == 200


def test_search_works():
    assert app.test_client().get("/api/search?q=hub").get_json() == ["USB-C Hub"]
