from app.config import redact_url


def test_redact_url_removes_api_key() -> None:
    url = "https://api.the-odds-api.com/v4/sports/basketball_wnba/events?apiKey=secret123&dateFormat=iso"
    assert redact_url(url) == "https://api.the-odds-api.com/v4/sports/basketball_wnba/events?apiKey=REDACTED&dateFormat=iso"


def test_redact_url_without_key_is_unchanged() -> None:
    url = "https://api.the-odds-api.com/v4/sports"
    assert redact_url(url) == url


def test_redact_url_sanitizes_http_error_messages() -> None:
    message = (
        "Client error '401 Unauthorized' for url "
        "'https://api.the-odds-api.com/v4/events/123/odds?apiKey=secret-value&markets=player_rebounds'"
    )

    redacted = redact_url(message)

    assert "secret-value" not in redacted
    assert "apiKey=REDACTED&markets=player_rebounds" in redacted
