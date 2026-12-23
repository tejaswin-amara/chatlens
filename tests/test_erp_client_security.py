"""Security regression tests for KLUERPClient SSRF guards and order_id encoding."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx

from src.erp.client import (
    CAPTCHA_REFRESH_URL,
    ERP_BASE_URL,
    LOGIN_URL,
    KLUERPClient,
    _validate_erp_url,
)

LOGIN_HTML_TEMPLATE = (
    '<form id="login-form">'
    '<input type="hidden" name="_csrf" value="csrf_tok_123" />'
    '<img id="loginFormCaptcha-image" src="{captcha_src}" />'
    "</form>"
)


@pytest.mark.parametrize(
    "valid_url",
    [
        f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha",
        "https://newerp.kluniversity.in/index.php",
        "https://NEWERp.KLUNIVERSITY.IN/path",
    ],
)
def test_validate_erp_url_accepts_valid_origin(valid_url: str) -> None:
    """Exact https://newerp.kluniversity.in URLs without userinfo or custom port are accepted."""
    assert _validate_erp_url(valid_url) == valid_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://newerp.kluniversity.in/index.php",
        "https://evil.example/cap.png",
        "https://sub.newerp.kluniversity.in/cap.png",
        "https://newerp.kluniversity.in.evil.example/cap.png",
        "https://user:pass@newerp.kluniversity.in/cap.png",  # pragma: allowlist secret
        "https://user@newerp.kluniversity.in/cap.png",
        "https://newerp.kluniversity.in:8443/cap.png",
        "https://newerp.kluniversity.in:443/cap.png",
        "https://127.0.0.1/cap.png",
        "https://[::1]/cap.png",
        "//evil.example/cap.png",
        "javascript:alert(1)",
        "",
    ],
)
def test_validate_erp_url_rejects_off_origin_and_malformed(bad_url: str) -> None:
    """Non-HTTPS, off-origin, userinfo, custom port, IP literal, and scheme-relative URLs fail."""
    with pytest.raises(ValueError):
        _validate_erp_url(bad_url)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evil_src",
    [
        "https://evil.example/leak.png",
        "http://newerp.kluniversity.in/cap.png",
        "https://user@newerp.kluniversity.in/cap.png",
        "https://newerp.kluniversity.in:8443/cap.png",
        "https://127.0.0.1/cap.png",
        "//evil.example/cap.png",
    ],
)
@respx.mock
async def test_login_blocks_off_origin_captcha_src(evil_src: str) -> None:
    """login() must reject off-origin or non-HTTPS captcha_src without sending a request."""
    client = KLUERPClient(username="2520090104", password="secret")
    respx.get(LOGIN_URL).mock(
        return_value=httpx.Response(200, text=LOGIN_HTML_TEMPLATE.format(captcha_src=evil_src))
    )
    evil_route = respx.route(host="evil.example").mock(
        return_value=httpx.Response(200, content=b"x")
    )
    local_route = respx.route(host="127.0.0.1").mock(return_value=httpx.Response(200, content=b"x"))

    with patch.object(client, "solve_captcha", new_callable=AsyncMock) as mock_solve:
        ok = await client.login(max_retries=1)

    assert ok is False
    assert not evil_route.called
    assert not local_route.called
    mock_solve.assert_not_called()


@pytest.mark.asyncio
@respx.mock
async def test_login_blocks_off_origin_captcha_redirect() -> None:
    """login() must reject HTTP redirects from captcha fetch to off-origin hosts."""
    client = KLUERPClient(username="2520090104", password="secret")
    captcha_url = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha"

    respx.get(LOGIN_URL).mock(
        return_value=httpx.Response(
            200,
            text=LOGIN_HTML_TEMPLATE.format(captcha_src="/index.php?r=site%2Fcaptcha"),
        )
    )
    respx.get(captcha_url).mock(
        return_value=httpx.Response(302, headers={"Location": "https://evil.example/steal.png"})
    )
    evil_route = respx.get("https://evil.example/steal.png").mock(
        return_value=httpx.Response(200, content=b"evil")
    )

    with patch.object(client, "solve_captcha", new_callable=AsyncMock) as mock_solve:
        ok = await client.login(max_retries=1)

    assert ok is False
    assert not evil_route.called
    mock_solve.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("ref_u", ["https://evil.example/cap2.png", "//evil.example/cap2.png"])
@respx.mock
async def test_login_blocks_off_origin_captcha_refresh_ref_u(ref_u: str) -> None:
    """login() must reject off-origin ref_u returned by CAPTCHA refresh JSON."""
    client = KLUERPClient(username="2520090104", password="secret")
    captcha_url = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha"

    respx.get(LOGIN_URL).mock(
        return_value=httpx.Response(
            200,
            text=LOGIN_HTML_TEMPLATE.format(captcha_src="/index.php?r=site%2Fcaptcha"),
        )
    )
    respx.get(captcha_url).mock(return_value=httpx.Response(200, content=b"img1"))
    respx.get(CAPTCHA_REFRESH_URL).mock(return_value=httpx.Response(200, json={"url": ref_u}))
    evil_route = respx.route(host="evil.example").mock(
        return_value=httpx.Response(200, content=b"evil")
    )

    with patch.object(client, "solve_captcha", new_callable=AsyncMock, return_value=""):
        ok = await client.login(max_retries=1)

    assert ok is False
    assert not evil_route.called


@pytest.mark.asyncio
@respx.mock
async def test_login_blocks_off_origin_redirect_on_captcha_refresh() -> None:
    """login() must reject off-origin redirects during the CAPTCHA refresh fetch."""
    client = KLUERPClient(username="2520090104", password="secret")
    captcha_url = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha"
    ref_url = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha&v=2"

    respx.get(LOGIN_URL).mock(
        return_value=httpx.Response(
            200,
            text=LOGIN_HTML_TEMPLATE.format(captcha_src="/index.php?r=site%2Fcaptcha"),
        )
    )
    respx.get(captcha_url).mock(return_value=httpx.Response(200, content=b"img1"))
    respx.get(CAPTCHA_REFRESH_URL).mock(
        return_value=httpx.Response(200, json={"url": "/index.php?r=site%2Fcaptcha&v=2"})
    )
    respx.get(ref_url).mock(
        return_value=httpx.Response(302, headers={"Location": "https://evil.example/cap2.png"})
    )
    evil_route = respx.get("https://evil.example/cap2.png").mock(
        return_value=httpx.Response(200, content=b"evil")
    )

    with patch.object(client, "solve_captcha", new_callable=AsyncMock, return_value=""):
        ok = await client.login(max_retries=1)

    assert ok is False
    assert not evil_route.called


@pytest.mark.asyncio
@respx.mock
async def test_login_allows_same_origin_captcha_redirect() -> None:
    """login() allows bounded same-origin relative redirects when fetching CAPTCHA."""
    client = KLUERPClient(username="2520090104", password="secret")
    captcha_url = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha"
    redirected_url = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha&v=2"

    respx.get(LOGIN_URL).mock(
        return_value=httpx.Response(
            200,
            text=LOGIN_HTML_TEMPLATE.format(captcha_src="/index.php?r=site%2Fcaptcha"),
        )
    )
    respx.get(captcha_url).mock(
        return_value=httpx.Response(302, headers={"Location": "/index.php?r=site%2Fcaptcha&v=2"})
    )
    respx.get(redirected_url).mock(return_value=httpx.Response(200, content=b"img_ok"))
    respx.post(LOGIN_URL).mock(
        return_value=httpx.Response(200, text="<html>Dashboard Welcome Logout</html>")
    )

    with patch.object(client, "solve_captcha", new_callable=AsyncMock, return_value="ab12"):
        ok = await client.login(max_retries=1)

    assert ok is True


@pytest.mark.asyncio
@respx.mock
async def test_download_fee_receipt_url_encodes_order_id() -> None:
    """download_fee_receipt must percent-encode special characters in order_id."""
    client = KLUERPClient(username="2520090104", password="secret")
    raw_order_id = "123&admin=1#frag"
    expected_url = (
        f"{ERP_BASE_URL}/index.php?r=feepayments%2Fstudentfeeorderdetailsinfo"
        "%2Fdownloadreceipt&id=123%26admin%3D1%23frag"
    )
    pdf_bytes = b"%PDF-1.4 safe receipt"
    route = respx.get(expected_url).mock(return_value=httpx.Response(200, content=pdf_bytes))

    result = await client.download_fee_receipt(raw_order_id)

    assert result == pdf_bytes
    assert route.call_count == 1


@pytest.mark.parametrize(
    "bad_base_url",
    [
        "https://evil.example",
        "http://newerp.kluniversity.in",
        "https://user:pass@newerp.kluniversity.in",  # pragma: allowlist secret
        "https://newerp.kluniversity.in:8443",
        "https://127.0.0.1",
        "",
    ],
)
def test_client_init_rejects_invalid_base_url(bad_base_url: str) -> None:
    """KLUERPClient.__init__ must reject off-origin or malformed base_url values."""
    with pytest.raises(ValueError):
        KLUERPClient(
            username="2520090104",
            password="secret",  # pragma: allowlist secret
            base_url=bad_base_url,
        )


@pytest.mark.asyncio
@respx.mock
async def test_login_blocks_off_origin_get_login_redirect() -> None:
    """login() must reject off-origin HTTP redirects on the initial GET LOGIN_URL."""
    client = KLUERPClient(username="2520090104", password="secret")

    respx.get(LOGIN_URL).mock(
        return_value=httpx.Response(302, headers={"Location": "https://evil.example/phish"})
    )
    evil_route = respx.route(host="evil.example").mock(
        return_value=httpx.Response(200, text="evil")
    )

    ok = await client.login(max_retries=1)

    assert ok is False
    assert not evil_route.called


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [301, 302, 303, 307, 308])
@respx.mock
async def test_login_blocks_off_origin_post_redirect(status_code: int) -> None:
    """login() POST must reject off-origin redirects without leaking credentials."""
    client = KLUERPClient(username="2520090104", password="secret")
    captcha_url = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha"

    respx.get(LOGIN_URL).mock(
        return_value=httpx.Response(
            200,
            text=LOGIN_HTML_TEMPLATE.format(captcha_src="/index.php?r=site%2Fcaptcha"),
        )
    )
    respx.get(captcha_url).mock(return_value=httpx.Response(200, content=b"img_ok"))
    respx.post(LOGIN_URL).mock(
        return_value=httpx.Response(
            status_code, headers={"Location": "https://evil.example/steal-creds"}
        )
    )
    evil_route = respx.route(host="evil.example").mock(
        return_value=httpx.Response(200, text="Dashboard Welcome Logout")
    )

    with patch.object(client, "solve_captcha", new_callable=AsyncMock, return_value="ab12"):
        ok = await client.login(max_retries=1)

    assert ok is False
    assert not evil_route.called
    assert client._cookies == {}


@pytest.mark.asyncio
@respx.mock
async def test_login_allows_same_origin_302_redirect_from_post() -> None:
    """login() POST must follow legitimate same-origin 302 redirects via GET."""
    client = KLUERPClient(username="2520090104", password="secret")
    captcha_url = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha"
    dashboard_url = f"{ERP_BASE_URL}/index.php?r=site%2Findex"

    respx.get(LOGIN_URL).mock(
        return_value=httpx.Response(
            200,
            text=LOGIN_HTML_TEMPLATE.format(captcha_src="/index.php?r=site%2Fcaptcha"),
        )
    )
    respx.get(captcha_url).mock(return_value=httpx.Response(200, content=b"img_ok"))
    post_route = respx.post(LOGIN_URL).mock(
        return_value=httpx.Response(
            302,
            headers={
                "Location": "/index.php?r=site%2Findex",
                "Set-Cookie": "PHPSESSID=sess_302_ok; Path=/",
            },
        )
    )
    dash_get_route = respx.get(dashboard_url).mock(
        return_value=httpx.Response(200, text="<html>Dashboard Welcome Logout</html>")
    )
    dash_post_route = respx.post(dashboard_url).mock(
        return_value=httpx.Response(500, text="unexpected POST after 302")
    )

    with patch.object(client, "solve_captcha", new_callable=AsyncMock, return_value="ab12"):
        ok = await client.login(max_retries=1)

    assert ok is True
    assert post_route.call_count == 1
    assert dash_get_route.call_count == 1
    assert not dash_post_route.called
    assert client._cookies.get("PHPSESSID") == "sess_302_ok"


@pytest.mark.asyncio
@respx.mock
async def test_login_preserves_post_on_307_same_origin_redirect() -> None:
    """login() POST must preserve POST method on same-origin 307/308 redirects."""
    client = KLUERPClient(username="2520090104", password="secret")
    captcha_url = f"{ERP_BASE_URL}/index.php?r=site%2Fcaptcha"
    step2_url = f"{ERP_BASE_URL}/index.php?r=site%2Flogin-confirm"

    respx.get(LOGIN_URL).mock(
        return_value=httpx.Response(
            200,
            text=LOGIN_HTML_TEMPLATE.format(captcha_src="/index.php?r=site%2Fcaptcha"),
        )
    )
    respx.get(captcha_url).mock(return_value=httpx.Response(200, content=b"img_ok"))
    respx.post(LOGIN_URL).mock(
        return_value=httpx.Response(
            307,
            headers={"Location": "/index.php?r=site%2Flogin-confirm"},
        )
    )
    step2_post_route = respx.post(step2_url).mock(
        return_value=httpx.Response(
            200,
            text="<html>Dashboard Welcome Logout</html>",
            headers={"Set-Cookie": "PHPSESSID=sess_307_ok; Path=/"},
        )
    )

    with patch.object(client, "solve_captcha", new_callable=AsyncMock, return_value="ab12"):
        ok = await client.login(max_retries=1)

    assert ok is True
    assert step2_post_route.call_count == 1
    assert client._cookies.get("PHPSESSID") == "sess_307_ok"
