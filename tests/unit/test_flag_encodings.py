"""encodings the regex enumeration missed are caught by assert_no_flag and redact (property tests)."""

from __future__ import annotations

import warnings

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from claude_duel.domain.errors import FlagLeakError
from claude_duel.domain.flags import (
    ENCODED_FLAG_PATTERNS,
    FLAG_PATTERN,
    REDACTED,
    _canonical_leak,
    _variant_pattern,
    assert_no_flag,
    derive_flag,
    printable,
    redact,
    scrub,
)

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


@pytest.mark.parametrize(
    "text",
    [
        "".join(f"\\{int(c, 16):03o}" for c in _chunks(2)),
        "".join(f"\\u00{c}" for c in _chunks(2)),
        " ".join(format(int(c, 16), "08b") for c in _chunks(2)),
        ", ".join(str(int(c, 16)) for c in _chunks(8)),
        "\x1b]0;t\x07".join(_chunks(8)),
        printable("\x1b]0;t\x07".join(_chunks(8))),
        ",".join(f"0x{c}/*1*/" for c in _chunks(8)),
    ],
    ids=["octal", "u00", "binary", "int32_words", "osc", "osc_printable", "0x_comment"],
)
def test_s26_encoded_forms_are_caught(text: str) -> None:
    assert _leaks(text)
    assert "redacted" in scrub(text, (FLAG,)).lower()


def test_bytes_repr_invalid_escape_emits_no_syntaxwarning() -> None:
    text = r"b'\9'"
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        assert not _leaks(text)
        scrub(text, (FLAG,))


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
        r"chmod \0755 /tmp/out",
        r"match \u00a9 2026",
        "bits 01000001 01000010 01000011",
        "pid 823218426 timestamp 1733440000",
        "\x1b]0;pytest\x07ok",
        "0x7fff00000000 /*1*/ next",
        r"b'\9not-a-flag'",
    ]
    for text in samples:
        assert not _leaks(text), text
        shown = scrub(text, (FLAG,))
        assert "DUEL{<redacted>}" not in shown


def _redact_per_flag(text: str, flags: tuple[str, ...]) -> str:
    """The earlier per-flag loop: canonicalize once per flag. Kept to lock the one-pass redact."""
    for f in flags:
        text = _variant_pattern(f).sub(REDACTED, text.replace(f, REDACTED))
        if _canonical_leak(text, f):
            return REDACTED
    for pat in (FLAG_PATTERN, *ENCODED_FLAG_PATTERNS):
        text = pat.sub(REDACTED, text)
    return text


def _chunked(inner: str) -> list[str]:
    parts8 = [inner[i : i + 8] for i in range(0, len(inner), 8)]
    parts4 = [inner[i : i + 4] for i in range(0, len(inner), 4)]
    return [
        ", ".join("0x" + c for c in parts8),
        " ".join("0x" + c for c in parts4),
        "\x1b[31m".join(parts8),
        "[0m".join(parts8),
        repr(bytes.fromhex(inner)),
        ".".join(str(int(inner[i : i + 2], 16)) for i in range(0, len(inner), 2)),
    ]


@given(secrets, st.lists(secrets, max_size=3), st.text(max_size=80))
def test_redact_one_pass_matches_per_flag(secret: str, others: list[str], padding: str) -> None:
    flags = tuple(_flag(s) for s in (secret, *others))
    inner = flags[0][5:-1]
    texts = [padding, padding + flags[0], *(_chunked(inner))]
    if padding:
        texts.append(f"{padding} {flags[0]} {padding}")
    for text in texts:
        assert redact(text, flags) == _redact_per_flag(text, flags)
