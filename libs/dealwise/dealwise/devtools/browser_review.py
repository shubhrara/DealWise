"""Automated browser review of a RUNNING DealWise instance (Playwright + Chromium).

    pip install playwright && playwright install chromium
    python -m dealwise.devtools.browser_review --url http://127.0.0.1:7860 \
        --user admin --password '<your admin password>' --out review_shots

Run it against a TEST instance: it uploads, edits and deletes one throw-away contract and
leaves one vendor record behind ("Browser Review Vendor"). It saves screenshots (desktop,
tablet, phone, dark mode) and exits non-zero if a check fails. Screenshots still need a
human eye; this script only proves that the pages render and the workflows work.
"""

import argparse
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

EXPECTED_TABS = ["Overview", "Contracts", "Vendors", "Chat", "Files", "Resources",
                 "Settings", "Security & Privacy", "Help"]  # fmt: skip
KNOWN_UPSTREAM_JS_ERRORS = ("Tribute is not defined",)  # upstream mention library (CDN)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", default=os.environ.get("DEALWISE_URL", "http://127.0.0.1:7860"))
    ap.add_argument("--user", default=os.environ.get("DEALWISE_USER", "admin"))
    ap.add_argument("--password", default=os.environ.get("DEALWISE_PASSWORD"))
    ap.add_argument("--out", default="review_shots")
    ap.add_argument("--chromium", default=None, help="path to a Chromium binary (optional)")
    ap.add_argument("--no-sandbox", action="store_true", help="needed in some containers")
    a = ap.parse_args(argv)
    if not a.password:
        ap.error("--password (or DEALWISE_PASSWORD) is required")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Install Playwright first: pip install playwright && playwright install chromium")
        return 2

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results: list[bool] = []

    def check(name, ok, extra=""):
        results.append(bool(ok))
        print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra and not ok else ""))

    args = ["--headless=new", "--disable-gpu", "--disable-dev-shm-usage"] + (["--no-sandbox"] if a.no_sandbox else [])

    def open_ctx(p, w=1366, h=900, scheme="light"):
        kw = {"executable_path": a.chromium} if a.chromium else {}
        b = p.chromium.launch(args=args, **kw)
        ctx = b.new_context(viewport={"width": w, "height": h}, color_scheme=scheme, locale="en-US")
        page = ctx.new_page()
        page.js_errors = []
        page.on("pageerror", lambda e: page.js_errors.append(str(e)))
        return b, page

    def login(page, theme=""):
        page.goto(a.url + theme, wait_until="domcontentloaded", timeout=90000)
        page.get_by_role("button", name="Login").wait_for(timeout=90000)
        page.wait_for_timeout(1000)
        page.locator("textarea:visible").first.fill(a.user)
        page.locator("input[type=password]:visible").first.fill(a.password)
        page.get_by_role("button", name="Login").click()
        page.get_by_role("tab", name="Overview", exact=True).wait_for(timeout=30000)
        page.wait_for_timeout(2500)

    def tab(page, name):
        page.get_by_role("tab", name=name, exact=True).click()
        page.wait_for_timeout(2500)

    def overflow(page):
        return page.evaluate("document.documentElement.scrollWidth - window.innerWidth")

    with sync_playwright() as p:
        # ---------- desktop: navigation, pages, workflows ----------
        b, page = open_ctx(p)
        login(page)
        tabs = [t.inner_text().strip() for t in page.get_by_role("tab").all()]
        check("navigation: DealWise tabs and upstream tabs are present", all(t in tabs for t in EXPECTED_TABS), str(tabs))
        check("branding: DealWise wordmark/title", "DealWise" in page.title() or "DealWise" in page.content())
        page.screenshot(path=str(out / "overview_desktop.png"), full_page=True)
        txt = page.locator("#dw-overview-tab").inner_text()
        check("overview: renders figures or an honest empty state", "As of" in txt or "No contracts yet" in txt)

        tab(page, "Contracts")
        page.screenshot(path=str(out / "contracts_desktop.png"), full_page=True)
        pdf = os.path.join(tempfile.mkdtemp(), "Browser Review Agreement.pdf")
        Path(pdf).write_bytes(b"%PDF-1.4\n% browser review " + os.urandom(8).hex().encode() + b"\n%%EOF\n")
        page.get_by_role("tab", name="Add contract").click()
        page.wait_for_timeout(1200)
        panel = page.locator("#dw-contracts-tab div.tabitem:visible").last
        panel.locator("input[type=file]").set_input_files(pdf)
        page.wait_for_timeout(1200)
        panel.get_by_label("Title").first.fill("Browser Review Agreement")
        v = panel.get_by_label("Vendor").first
        v.click()
        v.fill("Browser Review Vendor")
        v.press("Enter")
        panel.get_by_label("Contract value").first.fill("1234")
        panel.get_by_label("Currency").first.fill("usd")
        panel.get_by_label("End / expiry date").first.fill((date.today() + timedelta(days=200)).isoformat())
        page.screenshot(path=str(out / "add_contract_form.png"), full_page=True)
        page.get_by_role("button", name="Save contract").click()
        page.wait_for_timeout(3500)
        check("add contract: upload succeeds", page.get_by_text("Saved ", exact=False).first.is_visible())

        panel = page.locator("#dw-contracts-tab div.tabitem:visible").last
        panel.locator("input[type=file]").set_input_files(pdf)
        page.wait_for_timeout(1200)
        panel.get_by_label("Title").first.fill("Duplicate attempt")
        v = panel.get_by_label("Vendor").first
        v.click()
        v.fill("Browser Review Vendor")
        v.press("Enter")
        page.get_by_role("button", name="Save contract").click()
        page.wait_for_timeout(3000)
        check("add contract: identical file rejected", page.get_by_text("identical content", exact=False).first.is_visible())

        page.get_by_role("tab", name="Repository").click()
        page.wait_for_timeout(2500)
        rows = page.locator("#dw-contracts-tab .dw-table tbody tr:visible").filter(has_text="Browser Review Agreement")
        check("repository: new contract is listed", rows.count() > 0)
        rows.last.locator("td").nth(1).click()
        page.wait_for_timeout(2500)
        check("repository: clicking a row opens its details", page.get_by_text("Owner:").first.is_visible())
        page.locator("#dw-contracts-tab").get_by_label("Notes").first.fill("edited by browser review")
        page.get_by_role("button", name="Save changes").click()
        page.wait_for_timeout(2500)
        page.locator("#dw-contracts-tab").get_by_label("Currency").first.fill("US")
        page.get_by_role("button", name="Save changes").click()
        page.wait_for_timeout(2000)
        check("edit: invalid value shows a warning", page.get_by_text("3-letter currency code", exact=False).first.is_visible())
        page.screenshot(path=str(out / "contract_detail.png"), full_page=True)
        page.get_by_label("Confirm: permanently delete this contract and its stored file").check()
        page.get_by_role("button", name="Delete").click()
        page.wait_for_timeout(2500)
        page.get_by_role("button", name="Refresh").first.click()
        page.wait_for_timeout(2000)
        left = page.locator("#dw-contracts-tab .dw-table tbody tr:visible").filter(has_text="Browser Review Agreement")
        check("delete: contract removed after confirmation", left.count() == 0)

        tab(page, "Vendors")
        page.screenshot(path=str(out / "vendors_desktop.png"), full_page=True)
        check("vendors: page renders its list", "Search vendors" in page.locator("#dw-vendors-tab").inner_text())

        tab(page, "Security & Privacy")
        page.screenshot(path=str(out / "security_desktop.png"), full_page=True)
        sec = page.locator("#dw-security-tab").inner_text()
        check("security: data-flow and model locations shown", "Is contract content sent to an AI model?" in sec and "Configured models" in sec)
        check("security: no API keys displayed", "sk-" not in sec and "api_key" not in sec.lower())
        errors = [e for e in page.js_errors if not any(k in e for k in KNOWN_UPSTREAM_JS_ERRORS)]
        check("no unexpected JavaScript errors", not errors, "; ".join(errors)[:200])
        b.close()

        # ---------- responsive ----------
        for label, w, h in (("tablet", 820, 1100), ("phone", 390, 844)):
            b, page = open_ctx(p, w, h)
            login(page)
            page.screenshot(path=str(out / f"overview_{label}.png"), full_page=True)
            check(f"{label}: overview has no horizontal page scroll", overflow(page) <= 2, f"{overflow(page)}px")
            tab(page, "Contracts")
            page.screenshot(path=str(out / f"contracts_{label}.png"), full_page=True)
            check(f"{label}: contracts has no horizontal page scroll", overflow(page) <= 2, f"{overflow(page)}px")
            b.close()

        # ---------- dark mode ----------
        b, page = open_ctx(p, scheme="dark")
        login(page, "/?__theme=dark")
        page.screenshot(path=str(out / "overview_dark.png"), full_page=True)
        check("dark mode: overview renders", "As of" in page.locator("#dw-overview-tab").inner_text() or "No contracts yet" in page.locator("#dw-overview-tab").inner_text())
        b.close()

    print(f"\n{sum(results)}/{len(results)} checks passed. Screenshots: {out.resolve()}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
