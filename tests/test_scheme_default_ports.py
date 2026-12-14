import pytest

from linuxprint.discovery import classify


@pytest.mark.parametrize(
    ("scheme", "expected_port"),
    [
        ("ipp", 631),
        ("ipps", 631),
        ("socket", 9100),
        ("lpd", 515),
        ("http", 80),
        ("https", 443),
    ],
)
def test_portless_printer_uri_uses_scheme_default_port(scheme, expected_port):
    printer = classify(f"{scheme}://192.0.2.10/queue")

    assert printer is not None
    assert printer.port == expected_port


def test_printer_uri_keeps_explicit_port():
    printer = classify("socket://192.0.2.10:9123/queue")

    assert printer is not None
    assert printer.port == 9123
