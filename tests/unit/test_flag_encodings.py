"""encodings the regex enumeration missed are caught by assert_no_flag and redact (property tests)."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from claude_duel.domain.errors import FlagLeakError
from claude_duel.domain.flags import REDACTED, assert_no_flag, derive_flag, redact, scrub

FLAG = derive_flag("secret", "m1-r1-alice-0")
INNER = FLAG[5:-1]
secrets = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=4, max_size=12)
joiners = st.text(alphabet="ZQXzqx-_ ,:", min_size=1, max_size=3)
filler = st.sampled_from("0123456789abcdefXYZ")


def _leaks(text: str) -> bool:
    try:
        assert_no_flag(text, FLAG, "test")
    except FlagLeakError:
        return True
    return False


def _flag(secret: str) -> str:
    return derive_flag(secret, "c")


@given(secrets, st.integers(min_value=2, max_value=8), joiners)
def test_chunks_with_any_joiner(secret: str, size: int, joiner: str) -> None:
    inner = _flag(secret)[5:-1]
    text = joiner.join(inner[i : i + size] for i in range(0, len(inner), size))
    with pytest.raises(FlagLeakError):
        assert_no_flag(text, _flag(secret), "test")


@given(secrets, filler)
def test_interleaved_filler(secret: str, pad: str) -> None:
    text = "".join(c + pad for c in _flag(secret)[5:-1])
    with pytest.raises(FlagLeakError):
        assert_no_flag(text, _flag(secret), "test")


@given(secrets, st.integers(min_value=-5, max_value=5).filter(bool))
def test_shifted(secret: str, k: int) -> None:
    text = "".join(chr(ord(c) + k) for c in _flag(secret)[5:-1])
    with pytest.raises(FlagLeakError):
        assert_no_flag(text, _flag(secret), "test")


@settings(max_examples=30)
@given(secrets, st.integers(min_value=1, max_value=255))
def test_xor_hex(secret: str, key: int) -> None:
    text = bytes(b ^ key for b in _flag(secret).encode()).hex().upper()
    with pytest.raises(FlagLeakError):
        assert_no_flag(text, _flag(secret), "test")


def test_decimal_codes_and_redact_withholds() -> None:
    text = ",".join(str(ord(c)) for c in INNER)
    assert _leaks(text)
    assert redact(f"out: {text}", (FLAG,)) == REDACTED


@given(st.text(alphabet="0123456789abcdef \n", max_size=400))
def test_unrelated_hex_is_not_a_leak(text: str) -> None:
    assert not _leaks(text) or INNER[:16] in text.replace(" ", "").replace("\n", "")


def test_half_digest_still_caught_but_short_slices_pass() -> None:
    assert _leaks("Z".join(INNER[:16]))
    assert not _leaks(INNER[:15])


def _chunks(n: int) -> list[str]:
    return [INNER[i : i + n] for i in range(0, len(INNER), n)]


@pytest.mark.parametrize(
    "text",
    [
        ", ".join("0x" + c for c in _chunks(8)),
        " ".join("0x" + c for c in _chunks(4)),
        "{" + ",".join("0x" + INNER[i : i + 2] for i in range(0, len(INNER), 2)) + "}",
        "\x1b[31m".join(_chunks(8)),
        "[0m".join(_chunks(8)),
        "[31m".join(_chunks(8)),
        repr(bytes.fromhex(INNER)),
        ".".join(str(int(c, 16)) for c in _chunks(2)),
    ],
    ids=["0x8", "0x4", "c_array", "ansi_raw", "ansi_stripped", "ansi_31", "py_bytes", "dotted_decimal"],
)
def test_s25_chunked_forms_are_caught(text: str) -> None:
    assert _leaks(text)
    assert "redacted" in scrub(text, (FLAG,)).lower()


def test_letter_only_separators_remain_an_s5_3_residual() -> None:
    # hex-letter joiners still break every 16-char window (documented residual)
    assert not _leaks(" a ".join(_chunks(8)))
    assert not _leaks("e".join(_chunks(15)))


def test_s25_normal_output_is_not_a_leak() -> None:
    samples = [
        "pytest 8.3.4 passed in 12.5s",
        "listening on 127.0.0.1:8080",
        "\x1b[32mOK\x1b[0m build 1.2.3",
        "retry 3 times, timeout 30s, port 443",
        repr(b"hello world"),
        "ptr 0x7fff00000000",
    ]
    for text in samples:
        assert not _leaks(text), text
        shown = scrub(text, (FLAG,))
        assert "DUEL{<redacted>}" not in shown
