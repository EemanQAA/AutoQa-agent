"""`autoqa login URL`: you log in yourself in a real browser window; AutoQA saves that session.

AutoQA never types your password and never solves CAPTCHAs. You do the login (and any CAPTCHA or
2-step code) once by hand; the saved session file is then reused with --auth for scans and runs.
Treat the file like a password: it lets anyone who has it act as you on that site.
"""
from pathlib import Path

from playwright.sync_api import sync_playwright


def save_login(url, save_to="auth.json"):
    save_to = Path(save_to).resolve()
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=False)
        except Exception as e:
            raise SystemExit("Could not open a browser window (is there a screen? on a server, run this on your "
                             f"own computer and copy the file over).\n{e}")
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(url)
        print("\nA browser window opened. Log in there yourself (including any CAPTCHA or code).")
        input("When you are logged in, come back here and press Enter... ")
        ctx.storage_state(path=str(save_to))
        browser.close()
    print(f"Saved the logged-in session to {save_to}\nUse it with:  --auth {save_to.name}\n"
          "Keep this file private and delete it when you're done.")
    return save_to
