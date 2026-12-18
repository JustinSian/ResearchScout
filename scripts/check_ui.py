"""Optional browser acceptance test for a running localhost demo. Requires Playwright."""

import argparse
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def run(browser, width, base_url, output):
    page = browser.new_page(viewport={"width": width, "height": 930}, reduced_motion="reduce")
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("response", lambda res: errors.append(f"HTTP {res.status}") if res.status >= 400 else None)
    status = page.request.get(base_url + "/status").json()
    assert status["data"]["demo_db"] and status["engine"] == "classic" and not status["read_auth"]

    def capture(name):
        assert page.evaluate("document.body.scrollWidth") <= width, name
        expect(page.locator("#error")).to_be_hidden()
        if output:
            output.mkdir(exist_ok=True, parents=True)
            page.screenshot(path=output / f"{name}-{width}.png")

    def nav(view):
        page.locator(f"nav [data-page={view}]").click()

    last_submission = 0.0

    def pace_chat(route):
        # Each viewport shares the demo IP bucket. Stay below 30 requests/minute.
        nonlocal last_submission
        time.sleep(max(0, 2.05 - (time.monotonic() - last_submission)))
        last_submission = time.monotonic()
        route.continue_()

    page.route("**/chat", pace_chat)
    page.goto(base_url)
    page.wait_for_selector("#spot svg")
    capture("workbench")
    page.locator(".example").nth(2).click()

    def follow_up(question):
        count = page.locator(".turn").count()
        page.fill("#query", question)
        page.press("#query", "Enter")
        expect(page.locator(".answer")).to_have_count(count + 1)

    expect(page.locator(".answer").last).to_contain_text("22")
    if width <= 900:
        page.click("[data-sources]")
    expect(page.locator("#heading")).to_contain_text("22 篇")
    expect(page.locator(".paper")).to_have_count(22)
    capture("coauthors")
    page.click('#bars [data-year="2020"]')
    expect(page.locator(".paper")).to_have_count(4)
    page.locator(".paper").first.click()
    expect(page.locator("#mtitle")).to_have_text("论文与署名")
    expect(page.locator("#detail")).to_contain_text("周玉民")
    expect(page.locator("#detail")).to_contain_text("冉丕鑫")
    page.locator("#detail [data-person]").first.click()
    expect(page.locator("#mtitle")).to_have_text("学者画像")
    page.click("#close")
    page.click("#filters [data-reset]")
    page.locator(".other").nth(1).click()
    expect(page.locator(".paper")).to_have_count(3)
    page.click("#filters [data-reset]")
    page.select_option("#order", "old")
    expect(page.locator(".date b").first).to_have_text("2005")
    if width <= 900:
        page.click("#closeEvidence")
    follow_up("他们哪年合作最多？")
    expect(page.locator(".answer").last).to_contain_text("2020")
    expect(page.locator(".scope").last).to_contain_text("周玉民")
    expect(page.locator("#sourceList .source")).to_have_count(4)
    capture("conversation")
    page.reload()
    expect(page.locator(".turn")).to_have_count(2)
    follow_up("第一篇的作者有哪些？")
    expect(page.locator(".answer").last).to_contain_text("冉丕鑫")
    page.locator("[data-sources]").first.click()
    expect(page.locator("#heading")).to_be_visible()
    if width <= 900:
        page.click("#closeEvidence")
    for view in ("people", "works"):
        nav(view)
        page.wait_for_selector(".collection .source")
        capture(view)
        page.click('[data-search="慢阻肺"]')
        page.wait_for_selector(".collection .source")
        page.locator(".collection .source").first.click()
        expect(page.locator("#modal")).to_be_visible()
        page.click("#close")
    nav("pairs")
    page.fill("[name=a]", "关伟杰")
    page.fill("[name=b]", "钟南山")
    page.click("#two button")
    expect(page.locator("#heading")).to_contain_text("53 篇")
    expect(page.locator(".paper")).to_have_count(53)
    page.fill("[name=a]", "陈荣昌")
    page.click("#two button")
    expect(page.locator("#cand0 option")).to_have_count(2)
    nav("home")
    expect(page.locator(".turn")).to_have_count(3)
    page.click("#fresh")
    page.locator(".example").nth(1).click()
    expect(page.locator('#sourceList .source[data-wid="8030"]')).to_have_count(1)
    page.click("#past")
    expect(page.locator("[data-history]")).to_have_count(2)
    page.locator("[data-history]").nth(1).click()
    expect(page.locator(".turn")).to_have_count(3)
    follow_up("这篇论文引用过哪些论文？")
    expect(page.locator(".scope").last).to_contain_text("8088")
    page.click("#past")
    page.locator("[data-history]").nth(1).click()
    expect(page.locator(".answer").last).to_contain_text("Tiotropium")
    if width > 500:
        page.click("#prefs")
        page.fill("#setTopic input", "哮喘")
        page.click("#setTopic button")
        expect(page.locator(".answer").last).to_contain_text("已记住")
        page.fill("#query", "找量子光学专家")
        page.click("#send")
        expect(page.locator(".answer").last).to_contain_text("资料不足")
        page.click("#prefs")
        page.click("#forget")
        expect(page.locator(".answer").last).to_contain_text("已停用")
    page.click("#fresh")
    follow_up("钟南山是谁")
    first = page.locator(".answer").first
    expect(first).to_contain_text("Nanshan Zhong")
    expect(first.locator("li")).to_have_count(3)
    expect(first.locator("li").last).to_be_visible()
    capture("profile")
    follow_up("介绍一下钟南山")
    assert page.locator(".answer").last.inner_text() == first.inner_text()
    follow_up("他的合作者有哪些？")
    expect(page.locator(".answer").last.locator("li").first).to_contain_text("关伟杰 · 共同论文 53 篇")
    page.click("#past")
    page.click("#clearPast")
    page.wait_for_selector("#spot svg")
    page.click("#past")
    expect(page.locator("[data-history]")).to_have_count(0)
    page.click("#close")
    assert not errors, errors
    page.close()
    print(f"UI OK ({width}px)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8020, type=int)
    parser.add_argument("--browser", help="Optional path to local Chromium")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.browser, headless=True)
        for width in (1400, 390, 320):
            run(browser, width, f"http://127.0.0.1:{args.port}", args.screenshots)
        browser.close()
