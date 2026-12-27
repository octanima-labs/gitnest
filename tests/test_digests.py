from types import SimpleNamespace

import pytest

from gitnest import config, digests
from gitnest.digests import (
    DigestConflictError,
    ExpectedDigest,
    Verification,
    checksum_entries,
    is_release_checksum_name,
    parse_sha256,
    per_asset_checksum_names,
    single_digest,
)

HASH_A = "a" * 64
HASH_B = "0123456789abcdef" * 4


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (HASH_B, HASH_B),
        (HASH_B.upper(), HASH_B),
        (f"sha256:{HASH_B}", HASH_B),
        (f"SHA256:{HASH_B.upper()}", HASH_B),
        (f"  {HASH_B}\n", HASH_B),
    ],
)
def test_parse_sha256_accepts_hex_in_any_case_with_optional_prefix(text, expected) -> None:
    assert parse_sha256(text) == expected


@pytest.mark.parametrize("text", ["1234", "", "g" * 64, "a" * 63, "a" * 65, f"sha512:{HASH_A}", f"md5:{HASH_A}"])
def test_parse_sha256_rejects_other_values_explaining_the_format(text) -> None:
    with pytest.raises(ValueError, match=r"64 hexadecimal characters, optionally prefixed with sha256:"):
        parse_sha256(text)


def test_file_sha256_hashes_in_chunks(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(digests, "HASH_CHUNK_SIZE", 3)
    path = tmp_path / "file"
    path.write_bytes(b"hello world")

    assert digests.file_sha256(path) == "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"


def test_per_asset_checksum_names() -> None:
    assert per_asset_checksum_names("tool.tar.gz") == ("tool.tar.gz.sha256", "tool.tar.gz.sha256sum")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("SHA256SUMS", True),
        ("sha256sums.txt", True),
        ("checksums.txt", True),
        ("tool_1.0_checksums.txt", True),  # goreleaser
        ("terraform_1.9.0_SHA256SUMS", True),  # HashiCorp
        ("SHA256SUMS.asc", False),
        ("terraform_1.9.0_SHA256SUMS.sig", False),
        ("checksums.txt.pem", False),
        ("checksums.txt.sigstore.json", False),
        ("checksums.txt.minisig", False),
        ("tool.tar.gz.sha256", False),
        ("tool.tar.gz", False),
    ],
)
def test_release_checksum_names(name, expected) -> None:
    assert is_release_checksum_name(name) is expected


def test_gnu_lines_text_and_binary_mode() -> None:
    text = f"{HASH_A}  tool.tar.gz\n{HASH_B} *other.zip\n"

    assert checksum_entries(text, "tool.tar.gz") == [HASH_A]
    assert checksum_entries(text, "other.zip") == [HASH_B]
    assert checksum_entries(text, "missing.zip") == []


def test_goreleaser_checksums_with_dot_slash_and_upper_case() -> None:
    text = f"{HASH_B.upper()}  ./tool_1.0_linux_amd64.tar.gz\n"

    assert checksum_entries(text, "tool_1.0_linux_amd64.tar.gz") == [HASH_B]


def test_bsd_lines() -> None:
    text = f"SHA256 (tool.tar.gz) = {HASH_A}\nMD5 (tool.tar.gz) = {'c' * 32}\n"

    assert checksum_entries(text, "tool.tar.gz") == [HASH_A]


def test_names_match_exactly() -> None:
    text = f"{HASH_A}  tool.tar.gz.sig\n{HASH_B}  my-tool.tar.gz\n"

    assert checksum_entries(text, "tool.tar.gz") == []


def test_hash_only_lines_count_only_in_per_asset_files() -> None:
    assert checksum_entries(f"{HASH_A}\n", "tool.tar.gz", per_asset=True) == [HASH_A]
    assert checksum_entries(f"{HASH_A}\n", "tool.tar.gz") == []
    assert checksum_entries(f"{HASH_A}  tool.tar.gz\n", "tool.tar.gz", per_asset=True) == [HASH_A]
    assert checksum_entries(f"{HASH_A}  other.tar.gz\n", "tool.tar.gz", per_asset=True) == []


def test_sha512_and_md5_lines_are_ignored() -> None:
    text = f"{'d' * 128}  tool.tar.gz\n{'e' * 32}  tool.tar.gz\n# comment\n\n{HASH_A}  tool.tar.gz\n"

    assert checksum_entries(text, "tool.tar.gz") == [HASH_A]


def test_duplicate_names_with_different_hashes_conflict() -> None:
    entries = [("SHA256SUMS", digest) for digest in checksum_entries(f"{HASH_A}  t\n{HASH_B}  t\n", "t")]

    with pytest.raises(DigestConflictError, match=rf"SHA256SUMS: {HASH_A}, SHA256SUMS: {HASH_B}.*--sha256"):
        single_digest("t", entries)


def test_agreeing_entries_give_the_first_file() -> None:
    assert single_digest("t", [("a.txt", HASH_A), ("b.txt", HASH_A)]) == ("a.txt", HASH_A)
    assert single_digest("t", []) is None


def test_verification_records_round_trip() -> None:
    verified = Verification.checked(HASH_A, ExpectedDigest(HASH_A, "checksum-file", "SHA256SUMS"))
    unverified = Verification.checked(HASH_B, None)

    assert verified.as_record() == {"sha256": HASH_A, "digest_source": "checksum-file", "checksum_file": "SHA256SUMS"}
    assert Verification.from_record(verified.as_record()) == verified
    assert Verification.from_record(unverified.as_record()) == unverified
    assert verified.label() == "verified (checksum-file SHA256SUMS)"
    assert unverified.label() == "unverified"


def test_old_records_and_directories_load_as_unknown() -> None:
    assert Verification.from_record({"kind": "archive"}) == Verification("unknown")
    assert Verification.from_record({"sha256": None, "digest_source": None}) == Verification("unknown")
    assert Verification.unknown().report() == {"status": "unknown", "source": None, "checksum_file": None, "sha256": None}


def test_mismatch_message_names_digests_and_source() -> None:
    error = digests.DigestMismatchError("tool.tar.gz", ExpectedDigest(HASH_A, "checksum-file", "SHA256SUMS"), HASH_B)

    assert str(error) == (
        f"SHA-256 mismatch for tool.tar.gz: expected {HASH_A} (checksum-file SHA256SUMS), got {HASH_B}"
    )


@pytest.mark.parametrize(("value", "expected"), [(None, False), (False, False), (True, True)])
def test_require_digest_setting(value, expected) -> None:
    conf = SimpleNamespace(get=lambda key: value if key == "REQUIRE_DIGEST" else None)

    assert config.require_digest(conf) is expected


@pytest.mark.parametrize("value", ["yes", 1, "true"])
def test_require_digest_rejects_non_booleans_naming_the_setting(value) -> None:
    conf = SimpleNamespace(get=lambda key: value if key == "REQUIRE_DIGEST" else None)

    with pytest.raises(ValueError, match="REQUIRE_DIGEST"):
        config.require_digest(conf)
