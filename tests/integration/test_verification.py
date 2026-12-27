"""SHA-256 verification against live releases: forge digests, checksum files, and required digests."""

from __future__ import annotations

from conftest import (
    BAT,
    BAT_DIGEST_SHA,
    BAT_DIGEST_TAG,
    BAT_MISMATCH_TAG,
    BAT_OLD_TAG,
    GH,
    GH_SHA,
    GH_TAG,
    dry_run,
    gitnest,
    gitnest_yaml,
    records,
    tag_dir,
)


def test_forge_digest_verifies_the_download() -> None:
    info = gitnest_yaml("download", f"{BAT}/{BAT_DIGEST_TAG}")

    assert info["filename"] == f"bat-{BAT_DIGEST_TAG}-x86_64-unknown-linux-gnu.tar.gz"
    assert info["asset"]["digest"] == BAT_DIGEST_SHA
    assert info["verification"] == {"status": "verified", "source": "forge", "checksum_file": None, "sha256": BAT_DIGEST_SHA}


def test_older_release_is_verified_by_its_checksum_file() -> None:
    report = dry_run(f"{GH}/{GH_TAG}")
    assert report["selected"] == "gh_2.40.0_linux_amd64.tar.gz"
    assert report["digest"]["source"] == "checksum-file"
    assert report["digest"]["checksum_file"] == "gh_2.40.0_checksums.txt"
    assert not tag_dir(GH, GH_TAG).exists()  # the dry run read the checksum file into memory only

    info = gitnest_yaml("download", f"{GH}/{GH_TAG}")
    assert info["verification"] == {
        "status": "verified", "source": "checksum-file", "checksum_file": "gh_2.40.0_checksums.txt", "sha256": GH_SHA,
    }
    assert sorted(path.name for path in tag_dir(GH, GH_TAG).iterdir()) == ["gh_2.40.0_linux_amd64.tar.gz"]


def test_require_digest_fails_on_a_release_without_digests() -> None:
    assert dry_run("--require-digest", f"{BAT}/{BAT_OLD_TAG}")["digest"]["blocked"] is True

    result = gitnest("install", "-D", "--require-digest", "--no-links", f"{BAT}/{BAT_OLD_TAG}", expect=1)

    assert "No SHA-256 digest is available" in result.stderr
    assert "--sha256" in result.stderr
    assert not tag_dir(BAT, BAT_OLD_TAG).exists()
    assert records(BAT) == []


def test_sha256_mismatch_leaves_no_file() -> None:
    wrong = "0" * 64
    result = gitnest("install", "-D", "--no-links", "--sha256", wrong, f"{BAT}/{BAT_MISMATCH_TAG}", expect=1)

    assert f"SHA-256 mismatch for bat-{BAT_MISMATCH_TAG}-x86_64-unknown-linux-gnu.tar.gz: expected {wrong} (user)" in result.stderr
    assert "The forge publishes another digest" in result.stderr
    assert f"Retry with: gitnest install -D --no-links --sha256 {wrong} {BAT}/{BAT_MISMATCH_TAG}" in result.stderr
    assert list(tag_dir(BAT, BAT_MISMATCH_TAG).iterdir()) == []
    assert records(BAT) == []
