"""Secure Boot v2: the keys that sign an image, and the digests a chip's eFuses trust.

Images are signed with espsecure, and the eFuses are espefuse's ESP32-S3 emulator.
"""
import io
from contextlib import ExitStack, redirect_stdout

import espsecure
import pytest
from espefuse import init_commands
from espefuse.efuse.esp32s3.emulate_efuse_controller import EmulateEfuseController

from conftest import FIXTURES
from idftool.secure_boot import SECTOR_SIZE, signers, trusted_digests

APP = FIXTURES / "esp32s3" / "app-v1.bin"


def signing_key(tmp_path, scheme="rsa3072"):
    path = tmp_path / f"{scheme}.pem"
    if not path.exists():
        with redirect_stdout(io.StringIO()):
            espsecure.main(["generate-signing-key", "--version", "2", "--scheme", scheme, str(path)])
    return path


def sign(tmp_path, image, *keys):
    out = tmp_path / f"{image.stem}-signed.bin"
    with redirect_stdout(io.StringIO()):
        espsecure.main(["sign-data", "--version", "2", "--keyfile", *map(str, keys),
                        "--output", str(out), str(image)])
    return out.read_bytes()


def digest(key):
    with open(key, "rb") as f:
        return espsecure._digest_sbv2_public_key(f)


@pytest.mark.parametrize("scheme", ["rsa3072", "ecdsa256", "ecdsa384"])
def test_a_signed_image_names_its_signer(tmp_path, scheme):
    key = signing_key(tmp_path, scheme)
    assert signers(sign(tmp_path, APP, key)) == [digest(key)]


def test_each_signer_is_named(tmp_path):
    main, backup = signing_key(tmp_path), signing_key(tmp_path, "ecdsa256")
    assert signers(sign(tmp_path, APP, main, backup)) == [digest(main), digest(backup)]


@pytest.mark.parametrize("data", [b"", b"\xff" * 0x2000, b"\xe9" + bytes(11) + b"\x09\x00" + bytes(2)],
                         ids=["empty", "erased", "truncated"])
def test_what_is_not_an_image_is_refused(data):
    with pytest.raises(ValueError, match="not an ESP image"):
        signers(data)


def test_an_unsigned_image_has_no_signer():
    assert signers(APP.read_bytes()) == []


def test_a_changed_image_has_no_signer(tmp_path):
    signed = bytearray(sign(tmp_path, APP, signing_key(tmp_path)))
    signed[0x100] ^= 0xFF
    assert signers(bytes(signed)) == []


def test_what_follows_the_signature_sector_is_ignored(tmp_path):
    key = signing_key(tmp_path)
    signed = sign(tmp_path, APP, key)
    assert len(signed) % SECTOR_SIZE == 0
    assert signers(signed + b"\xff" * 0x10000) == [digest(key)]


def emulator():
    with redirect_stdout(io.StringIO()):
        return EmulateEfuseController(efuse_file=None, debug=False)


def burn(esp, *keys):
    with ExitStack() as files, redirect_stdout(io.StringIO()), init_commands(esp=esp) as commands:
        commands.efuses.do_not_confirm = True
        commands.burn_key_digest([f"BLOCK_KEY{n}" for n in range(len(keys))],
                                 [files.enter_context(open(k, "rb")) for k in keys],
                                 [f"SECURE_BOOT_DIGEST{n}" for n in range(len(keys))])


def test_a_blank_chip_trusts_nothing():
    assert trusted_digests(emulator()) == frozenset()


def test_burned_digests_are_trusted_until_revoked(tmp_path):
    main, backup = signing_key(tmp_path), signing_key(tmp_path, "ecdsa256")
    esp = emulator()
    burn(esp, main, backup)
    assert trusted_digests(esp) == {digest(main), digest(backup)}

    with redirect_stdout(io.StringIO()), init_commands(esp=esp) as commands:
        commands.efuses.do_not_confirm = True
        commands.efuses["SECURE_BOOT_KEY_REVOKE0"].save(1)
        commands.efuses.burn_all()
    assert trusted_digests(esp) == {digest(backup)}
