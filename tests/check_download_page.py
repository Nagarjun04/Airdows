"""Check the download page with Playwright against a local preview or GitHub Pages."""

import json
import sys

from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080/"
SETUPS = {"x64": "AirdowsSetup.exe", "arm64": "AirdowsSetup-arm64.exe"}


def check_selection(page, cpu, mode, hashes):
    filename = SETUPS[cpu]
    assert page.locator(".buttons a").count() == 1
    assert page.locator("#installer").get_attribute("href").endswith("/" + filename)
    assert page.locator("#selection-mode").inner_text() == mode
    assert page.locator("#processor").input_value() == page.locator("#verify-arch").input_value() == cpu
    assert cpu.lower() in page.locator("#installer-details").inner_text().lower()
    assert (
        page.locator("#hash-command").text_content() == f"Get-FileHash .\\{filename} -Algorithm SHA256"
    )
    assert page.locator(".hash").text_content() == hashes[cpu]


def check_downloads(browser):
    page = browser.new_page(java_script_enabled=False)
    page.goto(URL)
    assert page.locator("#installer").get_attribute("href").endswith("/" + SETUPS["x64"])
    assert page.locator("#arm-fallback").get_attribute("href").endswith("/" + SETUPS["arm64"])
    assert not page.locator("#processor").is_visible()
    hashes = {
        "x64": page.locator(".hash").text_content(),
        "arm64": page.locator('#verify-arch option[value="arm64"]').get_attribute("data-digest"),
    }
    assert hashes["x64"] != hashes["arm64"]
    page.close()

    for platform, arch, bits, cpu, mode in [
        ("Windows", "arm", "64", "arm64", "Detected"),
        ("Windows", "x86", "64", "x64", "Detected"),
        ("Windows", "x86", "32", "x64", "Default"),
        ("Windows", "", "", "x64", "Default"),
        ("Windows", "denied", "", "x64", "Default"),
        ("Android", "arm", "64", "x64", "Default"),
        ("macOS", "arm", "64", "x64", "Default"),
        (None, "", "", "x64", "Default"),
        ("Windows", "delayed", "64", "x64", "Default"),
    ]:
        page = browser.new_page(reduced_motion="reduce")
        page.set_default_timeout(5000)
        page.add_init_script(
            "const [platform, architecture, bitness] = "
            + json.dumps([platform, arch, bits])
            + """;
            Object.defineProperty(navigator, "userAgentData", {value: platform ? {
              platform,
              getHighEntropyValues: async () => {
                if (architecture === "denied") throw Error("Permission denied");
                if (architecture === "delayed") return new Promise(resolve => {
                  window.respond = () => resolve({architecture: "x86", bitness: "64"});
                });
                return {architecture, bitness};
              }
            } : undefined});
            """
        )
        page.goto(URL)
        check_selection(page, cpu, mode, hashes)
        other = "arm64" if cpu == "x64" else "x64"
        page.locator("#processor").select_option(other)
        if arch == "delayed":
            page.evaluate("window.respond()")
        page.locator("#verify").click()
        assert page.locator("#checksum").is_visible()
        check_selection(page, other, "Manual", hashes)
        page.locator("#verify-arch").select_option(cpu)
        page.keyboard.press("Escape")
        check_selection(page, cpu, "Manual", hashes)
        page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge")
        check_downloads(browser)
        browser.close()
        print("Installer selection, manual overrides, checksums and fallbacks passed.")
