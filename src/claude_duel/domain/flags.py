"""Flag derivation, leak guards and the one shared redactor (``scrub``)."""

from __future__ import annotations

import ast
import base64
import codecs
import hashlib
import hmac
import re
import warnings
from collections.abc import Iterable
from functools import lru_cache
from typing import TYPE_CHECKING

from claude_duel.domain.errors import FlagLeakError

if TYPE_CHECKING:
    from claude_duel.domain.models import MatchState

FLAG_PATTERN = re.compile(r"DUEL\{[0-9a-f]{8,64}\}")
REDACTED = "DUEL{<redacted>}"
# Flag-shaped text in forms the literal pattern misses, for checks that don't know the flag (``duel sync`` on old
# logs): rot13 (``QHRY{...}``, hex a-f becomes n-s) and decimal byte lists (``68,85,69,76,123,...``).
_DEC_SEP = r"[^0-9]{1,3}"
ENCODED_FLAG_PATTERNS = (
    re.compile(r"(?i)QHRY\{[0-9n-s]{8,64}\}"),
    re.compile(_DEC_SEP.join(("68", "85", "69", "76", "123")) + rf"(?:{_DEC_SEP}[0-9]{{2,3}}){{8,65}}"),
)
# Key-, token- and secret-shaped text: OpenAI keys, ``api_key=...``/``authorization: ...``, long hex runs.
# ``KEY_PATTERNS`` alone is the backup's key scan: event hashes match the long-hex rule.
KEY_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|authorization)[\"':= ]+\S+"),
)
HEX_PATTERN = re.compile(r"\b[0-9a-fA-F]{32,}\b")
SECRET_PATTERNS = (*KEY_PATTERNS, HEX_PATTERN)
_GAP = r"[\W_]*"  # spaces, punctuation or newlines a challenge may put between characters
MIN_PART = 16  # halves of the 32-char digest are still a leak


FRAGMENT = 8  # SV-2: a reference payload may not share this many digest chars in a row with the flag


def shares_fragment(text: str, flag: str, size: int = FRAGMENT) -> bool:
    """Whether ``text`` contains any ``size``-char window of the flag's digest (case-insensitive)."""
    inner, low = _inner(flag).lower(), text.lower()
    return any(inner[i : i + size] in low for i in range(len(inner) - size + 1))


def derive_flag(secret: str, challenge_id: str) -> str:
    digest = hmac.new(secret.encode(), challenge_id.encode(), hashlib.sha256).hexdigest()
    return f"DUEL{{{digest[:32]}}}"


def flag_of(secret: str, cid: str, epoch: int = 0) -> str:
    """Flag of challenge ``cid`` built on repair try ``epoch``; epoch 0 is the original derivation."""
    return derive_flag(secret, cid if epoch == 0 else f"{cid}~{epoch}")


def _inner(flag: str) -> str:
    m = re.fullmatch(r"DUEL\{(.+)\}", flag)
    return m.group(1) if m else flag


def _texts(flag: str) -> tuple[list[str], list[str]]:
    """(case-insensitive forms, case-sensitive forms) a challenge could print instead of the flag."""
    inner = _inner(flag)
    parts = [inner[i : i + MIN_PART] for i in range(0, len(inner) - MIN_PART + 1, MIN_PART)]
    loose = [flag, inner, flag[::-1], inner[::-1], flag.encode().hex(), *parts, *(p[::-1] for p in parts)]
    loose += [codecs.encode(t, "rot13") for t in (flag, inner)]
    strict = [
        enc(raw.encode()).decode().rstrip("=")
        for raw in (flag, inner)
        for enc in (base64.b64encode, base64.urlsafe_b64encode, base64.b32encode)
    ]
    return loose, strict


def _spread(text: str) -> str:
    return _GAP.join(re.escape(c) for c in text if c.isalnum())


@lru_cache(maxsize=256)
def _variant_pattern(flag: str) -> re.Pattern[str]:
    loose, strict = _texts(flag)
    alts = [f"(?i:{_spread(t)})" for t in sorted(set(loose), key=len, reverse=True)]
    alts += [r"\s*".join(re.escape(c) for c in t) for t in sorted(set(strict), key=len, reverse=True)]
    return re.compile("|".join(alts))


_SHIFTS = 5  # Caesar-style +-1..5 per character
_DEC = re.compile(r"\d{2,3}")
_CSI = re.compile("\x1b?" r"\[[0-9;]*[A-Za-z]")  # CSI/SGR, including after printable() drops ESC
_OSC_FULL = re.compile("\x1b\\][^\x07]*?(?:\x07|\x1b\\\\)")  # ESC ] ... BEL or ST
_OSC_BARE = re.compile("\\][0-9]+;[^\x07]*?(?:\x07|\x1b\\\\)")  # same after printable() drops ESC
_OSC_PREFIX = re.compile(r"\][0-9]+;")  # leftover prefix once BEL/ST is gone
_HEX_PREFIX = re.compile(r"(?:0x|\\x)", re.IGNORECASE)
_0X_TOKEN = re.compile(r"0x([0-9a-fA-F]+)", re.IGNORECASE)
_OCTAL_ESC = re.compile(r"\\([0-7]{3})")
_U00_ESC = re.compile(r"\\u00([0-9a-fA-F]{2})", re.IGNORECASE)
_BINARY_BYTE = re.compile(r"[01]{8}")
_BYTES_REPR = re.compile(r"b(['\"])(?:\\.|[^\\])*?\1")
_MAX_WORD_DIGITS = 20  # uint64 fits in 20 decimal digits; keeps int() linear


@lru_cache(maxsize=256)
def _needles(flag: str) -> frozenset[str]:
    """every MIN_PART-char window of the digest under transforms a regex can't enumerate."""
    inner = _inner(flag)
    forms = [inner, inner[::-1], flag.encode().hex(), inner.encode().hex()]
    forms += ["".join(chr(ord(c) + k) for c in inner).lower() for k in range(-_SHIFTS, _SHIFTS + 1) if k]
    forms += [bytes(b ^ key for b in raw).hex() for raw in (flag.encode(), inner.encode()) for key in range(1, 256)]
    return frozenset(f[i : i + MIN_PART] for f in forms for i in range(len(f) - MIN_PART + 1))


def _strip_controls(text: str) -> str:
    """Drop CSI/SGR and OSC remnants so they don't inject hex digits (including after printable() drops ESC)."""
    text = _OSC_FULL.sub("", text)
    text = _OSC_BARE.sub("", text)
    text = _CSI.sub("", text)
    return _OSC_PREFIX.sub("", text)


def _hex_forms(text: str) -> tuple[str, str, str]:
    """Hex-only text and the every-other-char reductions used for single-character filler."""
    hexes = re.sub(r"[^0-9a-f]", "", text.lower())
    return hexes, hexes[::2], hexes[1::2]


def _decimal_byte_hex(text: str) -> str:
    """Split on non-digits and map each 0-255 value to a 2-digit hex byte (dotted decimal, byte dumps)."""
    out: list[str] = []
    for part in re.split(r"\D+", text):
        if part.isdigit():
            n = int(part)
            if n <= 255:
                out.append(f"{n:02x}")
    return "".join(out)


def _decimal_word_hex(text: str) -> str:
    """Map decimal integers above 255 to zero-padded hex words (16-bit, 32-bit, or 64-bit width)."""
    out: list[str] = []
    for part in re.split(r"\D+", text):
        if not part.isdigit() or len(part) > _MAX_WORD_DIGITS:
            continue
        n = int(part)
        if n <= 255:
            continue
        if n <= 0xFFFF:
            out.append(f"{n:04x}")
        elif n <= 0xFFFFFFFF:
            out.append(f"{n:08x}")
        elif n <= 0xFFFFFFFFFFFFFFFF:
            out.append(f"{n:016x}")
    return "".join(out)


def _octal_escape_hex(text: str) -> str:
    """Map ``\\ooo`` octal byte escapes to 2-digit hex."""
    return "".join(f"{int(part, 8):02x}" for part in _OCTAL_ESC.findall(text))


def _u00_escape_hex(text: str) -> str:
    """Map ``\\u00XX`` escapes to the XX hex byte."""
    return "".join(part.lower() for part in _U00_ESC.findall(text))


def _binary_byte_hex(text: str) -> str:
    """Map non-overlapping 8-bit binary runs to 2-digit hex bytes."""
    return "".join(f"{int(m.group(0), 2):02x}" for m in _BINARY_BYTE.finditer(text))


def _0x_token_hex(text: str) -> str:
    """Concatenate hex payloads of ``0x...`` tokens, ignoring digit-bearing filler between them."""
    return "".join(m.group(1).lower() for m in _0X_TOKEN.finditer(text))


def _bytes_repr_hex(text: str) -> list[str]:
    """Hex of any Python ``b'...'`` / ``b"..."`` literals that ``ast.literal_eval`` can decode."""
    found: list[str] = []
    for match in _BYTES_REPR.finditer(text):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                value = ast.literal_eval(match.group(0))
        except (SyntaxError, ValueError, MemoryError):
            continue
        if isinstance(value, bytes) and value:
            found.append(value.hex())
    return found


def _canonical(text: str) -> list[str]:
    """Order-preserving reductions of ``text``: separators, filler every other char, decimal codes,
    0x/\\x prefixes, CSI and OSC remnants stripped, decimal 0-255 as hex bytes, larger decimal
    words as zero-padded hex, octal and ``\\u00XX`` escapes, 8-bit binary runs, 0x tokens, and
    Python bytes literals."""
    stripped = _strip_controls(text)
    unwrapped = _HEX_PREFIX.sub("", stripped)  # second pass: 0x / \x must not drop a real 0 or \ followed by filler x
    codes = "".join(chr(v) for v in map(int, _DEC.findall(stripped)) if 32 <= v < 127)
    return [
        *_hex_forms(stripped),
        *_hex_forms(unwrapped),
        re.sub(r"\s", "", stripped.lower()),
        re.sub(r"[^0-9a-f]", "", codes.lower()),
        _decimal_byte_hex(stripped),
        _decimal_word_hex(stripped),
        _octal_escape_hex(text),
        _u00_escape_hex(text),
        _binary_byte_hex(stripped),
        _0x_token_hex(stripped),
        *_bytes_repr_hex(text),
    ]


def _windows_hit(forms: list[str], needles: frozenset[str]) -> bool:
    return any(f[i : i + MIN_PART] in needles for f in forms for i in range(len(f) - MIN_PART + 1))


def _canonical_leak(text: str, flag: str) -> bool:
    return _windows_hit(_canonical(text), _needles(flag))


@lru_cache(maxsize=256)
def _needle_union(flags: tuple[str, ...]) -> frozenset[str]:
    """Union of ``_needles`` for every flag, so ``redact`` can canonicalize the text once."""
    needles: set[str] = set()
    for f in flags:
        needles |= _needles(f)
    return frozenset(needles)


def assert_no_flag(text: str, flag: str, where: str) -> None:
    """Raise if ``flag`` or a derived form is in text: reversed, hex, base64/32, rot13, case-changed,
    spaced, split (0x/\\x prefixes, including 0x tokens with digit-bearing filler, ANSI/OSC remnants,
    decimal byte dumps, decimal words above 255, octal and ``\\u00XX`` escapes, 8-bit binary runs,
    Python bytes reprs, or interleaved filler), shifted, XOR-hex or as decimal codes. Letter-only
    separators remain a residual."""
    if flag in text or _variant_pattern(flag).search(text) or _canonical_leak(text, flag):
        raise FlagLeakError(f"flag would leak via {where}")


def redact(text: str, flags: tuple[str, ...] = ()) -> str:
    for f in flags:
        text = _variant_pattern(f).sub(REDACTED, text.replace(f, REDACTED))
    if flags and _windows_hit(_canonical(text), _needle_union(flags)):
        return REDACTED  # an encoding with no clean span to cut out; withhold the whole text
    for pat in (FLAG_PATTERN, *ENCODED_FLAG_PATTERNS):
        text = pat.sub(REDACTED, text)
    return text


def flag_shaped(text: str) -> bool:
    """Whether text holds anything shaped like a flag, plain or encoded, without knowing the flag."""
    return any(p.search(text) for p in (FLAG_PATTERN, *ENCODED_FLAG_PATTERNS))


# Terminal-unsafe code points: C0 except \t and \n, DEL, C1, and bidi overrides/isolates (a str.translate table).
UNPRINTABLE: dict[int, None] = dict.fromkeys(
    (*range(0x00, 0x09), *range(0x0B, 0x20), *range(0x7F, 0xA0), *range(0x202A, 0x202F), *range(0x2066, 0x206A))
)


def printable(text: str) -> str:
    """Drop characters that could drive the terminal (escape sequences, OSC 52, bidi spoofing)."""
    return text.translate(UNPRINTABLE)


def scrub(text: str, flags: tuple[str, ...] = ()) -> str:
    """The redactor for anything shown or logged: control characters, flags (and variants when known), secrets."""
    text = redact(printable(text), flags)
    for pat in SECRET_PATTERNS:
        text = pat.sub("<redacted>", text)
    return text


def last_flag_epoch(flag_epoch: int, n_build_errors: int = 0) -> int:
    """Last repair-try epoch whose flag is in play: ``max(flag_epoch, n_build_errors)``.

    The engine sets ``Challenge.flag_epoch = len(build_errors)`` for every built or
    forfeited challenge, so the two sides agree at the source. ``match_flags`` still
    takes the max so a log that records only one of them stays complete. A ladder
    ticker event carries ``flag_epoch`` only; the engine already pinned it.
    """
    return max(n_build_errors, flag_epoch)


def match_flags(state: MatchState, extra_cids: Iterable[str] = ()) -> list[str]:
    """Every flag the match ever used: each challenge (plus ``extra_cids``), each repair try and the built epoch.

    Shared by the engine guard, the logged reasoning summary, the renderers and ``duel backup``."""
    cids = set(state.challenges) | set(state.build_errors) | set(extra_cids)
    out: list[str] = []
    for cid in sorted(cids):
        ch = state.challenges.get(cid)
        last = last_flag_epoch(ch.flag_epoch if ch else 0, len(state.build_errors.get(cid, [])))
        out += challenge_flags(state.secret, cid, last)
    return out


def challenge_flags(secret: str, cid: str, last_epoch: int) -> list[str]:
    """One challenge's flags, repair tries 0 through ``last_epoch``; none without the secret (a log folded alone)."""
    return [flag_of(secret, cid, epoch) for epoch in range(last_epoch + 1)] if secret else []
