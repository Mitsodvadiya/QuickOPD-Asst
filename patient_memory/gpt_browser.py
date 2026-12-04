"""Human-initiated ChatGPT UI adapter for an authorized local PDF.

Ported from the verified Playwright/CDP controller flow in gs007:
Chrome must be launched by the operator with local remote debugging enabled,
and a permitted, signed-in ChatGPT profile. Never read or export cookies/tokens.
"""
from __future__ import annotations

import ipaddress
import os
import re
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .clinical import build_clinical_history_prompt

CHATGPT_URL = "https://chatgpt.com/"

PROMPT_SELECTOR = (
    'form[data-chatgpt-composer] [contenteditable="true"], '
    '[contenteditable="true"][aria-label="Ask ChatGPT"], #prompt-textarea'
)
SEND_BUTTON_SELECTOR = (
    'form button[aria-label^="Send"], button[data-testid="send-button"], '
    "button#composer-submit-button"
)
STOP_BUTTON_SELECTOR = 'form button[aria-label^="Stop"], button[data-testid="stop-button"]'
FILE_INPUT_SELECTOR = 'input[type="file"]'
USER_MSG_SELECTOR = '[data-chatgpt-search-unit-key$=":user"], [data-message-author-role="user"]'
ASSISTANT_MSG_SELECTOR = (
    '[data-chatgpt-search-unit-key$=":assistant"], '
    '[data-message-author-role="assistant"], [data-chatgpt-assistant-response]'
)
REPLY_TEXT_SELECTOR = '[data-response-body], [class*="MarkdownRoot"], .markdown'
POPUP_DISMISS_TEXT = r"^\s*(Not now|No thanks|Dismiss|Got it|Close|Maybe later|Stay logged out)\s*$"

RESPONSE_TIMEOUT_S = 600
UPLOAD_TIMEOUT_S = 180
STABLE_FOR_S = 4

SIGNED_OUT_JS = r"""() => [...document.querySelectorAll('button, a')]
    .some(e => e.offsetParent && /^\s*Log in\s*$/i.test(e.innerText))"""

MARK_OLD_JS = f"""() => {{
    const users = document.querySelectorAll('{USER_MSG_SELECTOR}');
    users.forEach(u => u.setAttribute('data-cc-old', '1'));
    return users.length;
}}"""

NEW_USER_MSG_JS = rf"""(start) => {{
    const users = [...document.querySelectorAll('{USER_MSG_SELECTOR}')];
    const last = users[users.length - 1];
    if (!last || last.hasAttribute('data-cc-old')) return false;
    return last.innerText.replace(/\s+/g, ' ').includes(start.slice(0, 40));
}}"""

LAST_REPLY_JS = rf"""() => {{
    const FOLLOWING = Node.DOCUMENT_POSITION_FOLLOWING;
    const users = [...document.querySelectorAll('{USER_MSG_SELECTOR}')];
    const lastUser = users[users.length - 1];
    const after = el => !lastUser || (lastUser.compareDocumentPosition(el) & FOLLOWING);
    const assistant = [...document.querySelectorAll('{ASSISTANT_MSG_SELECTOR}')].filter(after);
    const textOf = el => {{
        const parts = [...el.querySelectorAll('{REPLY_TEXT_SELECTOR}')];
        if (parts.length) return parts.map(p => p.innerText.trim()).join('\n\n');
        return el.innerText.replace(/^\s*ChatGPT said:\s*/, '');
    }};
    const text = assistant.map(e => textOf(e).trim()).filter(Boolean).join('\n\n');
    return {{count: assistant.length, text}};
}}"""


class BrowserProcessingError(RuntimeError):
    pass


def _ip_endpoint(endpoint: str) -> str:
    """Chrome's DevTools HTTP server rejects Host headers that are not an IP or
    localhost, so a Docker hostname such as host.docker.internal is resolved first."""
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or host in ("", "localhost"):
        return endpoint
    try:
        ipaddress.ip_address(host)
        return endpoint
    except ValueError:
        pass
    try:
        ip = socket.gethostbyname(host)
    except OSError as exc:
        raise BrowserProcessingError(f"Cannot resolve Chrome host '{host}'") from exc
    return urlunsplit(parts._replace(netloc=f"{ip}:{parts.port}" if parts.port else ip))


def chrome_status(endpoint: str) -> dict:
    """Quick, non-invasive check that the operator's Chrome is reachable."""
    import json
    import urllib.request

    try:
        if endpoint == "auto":
            ws = urlsplit(_resolve_endpoint(endpoint))
            socket.create_connection((ws.hostname, ws.port), timeout=3).close()
            return {"connected": True, "browser": "Chrome (your signed-in profile)"}
        url = _ip_endpoint(endpoint).rstrip("/") + "/json/version"
        with urllib.request.urlopen(url, timeout=3) as resp:
            info = json.load(resp)
        return {"connected": True, "browser": info.get("Browser", "Chrome")}
    except Exception:
        return {"connected": False, "browser": ""}


def _resolve_endpoint(endpoint: str) -> str:
    """Return an explicit CDP endpoint, or Chrome's own debugging port for the signed-in profile.

    In Docker, start.ps1 copies Chrome's DevToolsActivePort (port + path only, no profile data)
    to data/chrome_endpoint.txt and the host is CHROME_HOST (default host.docker.internal).
    """
    if endpoint != "auto":
        return _ip_endpoint(endpoint)
    handoff = Path(os.getenv("CHROME_ENDPOINT_FILE", "data/chrome_endpoint.txt"))
    port_file = handoff if handoff.is_file() else (
        Path.home() / "AppData/Local/Google/Chrome/User Data/DevToolsActivePort")
    try:
        port, socket_path = port_file.read_text(encoding="utf-8").splitlines()[:2]
        if not port.isdecimal() or not socket_path.startswith("/devtools/browser/"):
            raise ValueError("Invalid Chrome debugging endpoint")
    except (OSError, ValueError) as exc:
        raise BrowserProcessingError(
            "Chrome remote debugging is unavailable; enable it at chrome://inspect/#remote-debugging"
        ) from exc
    host = os.getenv("CHROME_HOST", "127.0.0.1")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        host = socket.gethostbyname(host)
    return f"ws://{host}:{port}{socket_path}"


def _dismiss_popups(page) -> None:
    """Close promo / tooltip dialogs that ChatGPT sometimes shows."""
    for _ in range(3):
        buttons = page.get_by_role("button", name=re.compile(POPUP_DISMISS_TEXT, re.I))
        if buttons.count() == 0:
            return
        try:
            buttons.first.click(timeout=2000)
            page.wait_for_timeout(500)
        except Exception:
            return


def _close_dialogs(page) -> None:
    for _ in range(3):
        if not page.locator('[role="dialog"]').filter(visible=True).count():
            break
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)


def _file_input(page):
    """The composer's file input; prefer one that accepts any file type or PDFs."""
    inputs = page.locator(FILE_INPUT_SELECTOR)
    if inputs.count() == 0:
        raise BrowserProcessingError("Could not find ChatGPT's file upload input.")
    for index in range(inputs.count()):
        accept = (inputs.nth(index).get_attribute("accept") or "").strip().lower()
        if not accept or accept == "*" or "pdf" in accept:
            return inputs.nth(index)
    return inputs.first


def _wait_attachment(page, filename: str, timeout: float = UPLOAD_TIMEOUT_S) -> None:
    """Wait until the selected PDF appears in ChatGPT's composer."""
    attachment = page.get_by_text(filename, exact=True)
    deadline = time.monotonic() + timeout
    stable_since = None
    while time.monotonic() < deadline:
        visible = attachment.count() > 0 and attachment.first.is_visible()
        if visible:
            stable_since = stable_since or time.monotonic()
            if time.monotonic() - stable_since >= 2:
                return
        else:
            stable_since = None
        page.wait_for_timeout(500)
    raise BrowserProcessingError(
        "PDF did not appear in ChatGPT after attachment; check upload limits and retry"
    )


def _find_enabled_send(page):
    send = page.locator(SEND_BUTTON_SELECTOR)
    for index in range(send.count()):
        btn = send.nth(index)
        try:
            if btn.is_visible() and btn.is_enabled():
                return btn
        except Exception:
            continue
    return None


def _wait_send_enabled(page, timeout: float = UPLOAD_TIMEOUT_S):
    deadline = time.time() + timeout
    while time.time() < deadline:
        btn = _find_enabled_send(page)
        if btn is not None:
            return btn
        page.wait_for_timeout(500)
    raise BrowserProcessingError("Timed out waiting for the Send button (file upload stuck?).")


def _our_message_shown(page, previous_users: int, prompt: str) -> bool:
    if page.locator(USER_MSG_SELECTOR).count() > previous_users:
        return True
    return bool(page.evaluate(NEW_USER_MSG_JS, re.sub(r"\s+", " ", prompt).strip()[:60]))


def _wait_for_reply(page, previous_users: int, prompt: str) -> str:
    """Wait until ChatGPT has finished answering the message just sent."""
    start = time.time()
    while not _our_message_shown(page, previous_users, prompt):
        if time.time() - start > 60:
            raise BrowserProcessingError("The PDF message did not appear in ChatGPT.")
        page.wait_for_timeout(500)

    last_text, stable_since = "", time.time()
    while True:
        now = time.time()
        if now - start > RESPONSE_TIMEOUT_S:
            raise BrowserProcessingError(f"No complete reply after {RESPONSE_TIMEOUT_S}s.")
        reply = page.evaluate(LAST_REPLY_JS)
        generating = page.locator(STOP_BUTTON_SELECTOR).filter(visible=True).count() > 0
        if not generating and not reply["text"] and now - start > 8:
            tail = page.evaluate("() => document.body.innerText.slice(-1500)")
            match = re.search(
                r"This response couldn.t load|Something went wrong|error in message stream|"
                r"There was an error generating a response|Network error",
                tail,
                re.I,
            )
            if match:
                raise BrowserProcessingError(f"ChatGPT failed: {match.group(0)}")
        text = reply["text"]
        if text != last_text or generating or not text:
            last_text, stable_since = text, now
        elif now - stable_since >= STABLE_FOR_S:
            return text
        page.wait_for_timeout(1000)


def extract_with_browser(pdf: Path, registration: str, page_count: int, endpoint: str = "http://127.0.0.1:9222") -> str:
    """Attach the selected PDF and prompt in one message, then read its reply.

    Follows gs007's Playwright/CDP send & reply-stability flow.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserProcessingError("Install Playwright and its browser support first") from exc

    pdf_path = Path(pdf).expanduser().resolve()
    if not pdf_path.is_file():
        raise BrowserProcessingError(f"PDF not found: {pdf}")

    prompt = build_clinical_history_prompt(registration, page_count, [pdf_path.name])

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.connect_over_cdp(_resolve_endpoint(endpoint), timeout=240000)
        except Exception as exc:
            raise BrowserProcessingError(
                "Could not connect to Chrome; allow remote debugging in Chrome and retry"
            ) from exc
        try:
            if not browser.contexts:
                raise BrowserProcessingError("No Chrome browser context is available")
            page = browser.contexts[0].new_page()
            try:
                page.bring_to_front()
                try:
                    page.goto(CHATGPT_URL, wait_until="domcontentloaded", timeout=90000)
                except Exception as exc:
                    raise BrowserProcessingError(f"Timed out loading ChatGPT ({type(exc).__name__})") from exc

                try:
                    page.wait_for_selector(PROMPT_SELECTOR, timeout=60000)
                    page.wait_for_timeout(1000)
                except Exception as exc:
                    raise BrowserProcessingError(
                        "ChatGPT composer is unavailable; sign in or complete the browser check"
                    ) from exc
                if page.locator(PROMPT_SELECTOR).count() == 0 or page.evaluate(SIGNED_OUT_JS):
                    raise BrowserProcessingError("ChatGPT is not signed in to this Chrome profile")

                _dismiss_popups(page)
                _close_dialogs(page)

                previous_users = page.evaluate(MARK_OLD_JS)
                try:
                    _file_input(page).set_input_files(
                        [str(pdf_path)], timeout=UPLOAD_TIMEOUT_S * 1000
                    )
                    _wait_attachment(page, pdf_path.name)
                except BrowserProcessingError:
                    raise
                except Exception as exc:
                    raise BrowserProcessingError(
                        f"Failed to attach PDF ({type(exc).__name__}); "
                        "check Chrome's upload state and retry"
                    ) from exc

                box = page.locator(PROMPT_SELECTOR).first
                try:
                    box.wait_for(state="visible", timeout=30000)
                    box.click(timeout=15000)
                    box.fill(prompt, timeout=60000)
                except Exception as exc:
                    _dismiss_popups(page)
                    _close_dialogs(page)
                    try:
                        box.click(force=True, timeout=15000)
                        box.fill(prompt, timeout=60000)
                    except Exception as retry_exc:
                        raise BrowserProcessingError(
                            f"Failed to enter prompt in ChatGPT ({type(retry_exc).__name__})"
                        ) from retry_exc

                send_btn = _wait_send_enabled(page, UPLOAD_TIMEOUT_S)
                try:
                    send_btn.click(timeout=30000)
                except Exception as exc:
                    raise BrowserProcessingError(f"Failed to click Send ({type(exc).__name__})") from exc

                return _wait_for_reply(page, previous_users, prompt)
            finally:
                try:
                    page.close()
                except Exception:
                    pass
        finally:
            try:
                browser.close()
            except Exception:
                pass
