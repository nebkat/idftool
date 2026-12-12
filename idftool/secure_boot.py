"""Secure Boot v2: which keys sign an image, and which a device trusts."""
import hashlib
import io
import struct
import zlib
from contextlib import redirect_stdout
from typing import Iterable

from esptool import ESPLoader

SECTOR_SIZE = 0x1000
SIG_BLOCK_SIZE = 1216
SIG_BLOCK_MAGIC = 0xE7
SIG_BLOCK_VERSION_RSA = 0x02
SIG_BLOCK_VERSION_ECDSA = 0x03
ECDSA_SHA_384 = 0x01
#: Curve ID in an ECDSA signature block → the curve, and the length of each coordinate.
_CURVES = {1: ('SECP192R1', 24), 2: ('SECP256R1', 32), 3: ('SECP384R1', 48)}

_DIGEST_SLOTS = {'SECURE_BOOT_DIGEST0': 0, 'SECURE_BOOT_DIGEST1': 1, 'SECURE_BOOT_DIGEST2': 2}


def signed_length(image: bytes) -> int:
    """Where the ESP image at the start of `image` ends and its signature sector begins."""
    from esptool.bin_image import ESP32FirmwareImage, LoadFirmwareImage
    from esptool.targets import CHIP_DEFS

    if len(image) < 14:
        raise ValueError("not an ESP image")
    chip_id = struct.unpack_from('<H', image, 12)[0]
    chip = next((name for name, rom in CHIP_DEFS.items()
                 if getattr(rom, 'IMAGE_CHIP_ID', None) == chip_id), None)
    if chip is None:
        raise ValueError(f"not an ESP image for a known chip (chip ID {chip_id})")
    try:
        parsed = LoadFirmwareImage(chip, image)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"not an ESP image: {e}") from e
    if not isinstance(parsed, ESP32FirmwareImage) or parsed.data_length is None:
        raise ValueError(f"{chip} images carry no Secure Boot v2 signature")
    length: int = parsed.data_length + (32 if parsed.append_digest else 0)
    return -(-length // SECTOR_SIZE) * SECTOR_SIZE


def signers(image: bytes) -> list[bytes]:
    """The key digest of each signature block that verifies the ESP image at the start of `image`."""
    end = signed_length(image)
    sector = image[end:end + SECTOR_SIZE]
    if len(sector) < SECTOR_SIZE:
        return []
    found = []
    for index in range(3):
        block = sector[index * SIG_BLOCK_SIZE:(index + 1) * SIG_BLOCK_SIZE]
        digest = _verified_key_digest(block, image[:end])
        if digest is not None:
            found.append(digest)
    return found


def _verified_key_digest(block: bytes, signed: bytes) -> 'bytes | None':
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils

    if block[0] != SIG_BLOCK_MAGIC or struct.unpack_from('<I', block, 1196)[0] != zlib.crc32(block[:1196]):
        return None
    try:
        if block[1] == SIG_BLOCK_VERSION_RSA:
            if block[4:36] != hashlib.sha256(signed).digest():
                return None
            n, e, _rinv, _m_prime, signature = struct.unpack_from('<384sI384sI384s', block, 36)
            rsa.RSAPublicNumbers(e, int.from_bytes(n, 'little')).public_key().verify(
                signature[::-1], block[4:36],
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
                utils.Prehashed(hashes.SHA256()))
            return hashlib.sha256(block[36:812]).digest()
        if block[1] == SIG_BLOCK_VERSION_ECDSA:
            sha384 = block[2] == ECDSA_SHA_384
            image_digest = (hashlib.sha384 if sha384 else hashlib.sha256)(signed).digest()
            key_at = 52 if sha384 else 36
            if block[4:key_at] != image_digest:
                return None
            width = 96 if sha384 else 64
            curve_id, point, rs = block[key_at], block[key_at + 1:key_at + 1 + width], \
                block[key_at + 1 + width:key_at + 1 + 2 * width]
            curve_name, length = _CURVES[curve_id]
            key = ec.EllipticCurvePublicNumbers(
                int.from_bytes(point[:length], 'little'), int.from_bytes(point[length:2 * length], 'little'),
                getattr(ec, curve_name)()).public_key()
            signature = utils.encode_dss_signature(
                int.from_bytes(rs[:length], 'little'), int.from_bytes(rs[length:2 * length], 'little'))
            hash_type = hashes.SHA384() if curve_id == 3 else hashes.SHA256()
            key.verify(signature, image_digest, ec.ECDSA(utils.Prehashed(hash_type)))
            return hashlib.sha256(block[key_at:key_at + 1 + width]).digest()
    except (InvalidSignature, KeyError, ValueError):
        return None
    return None


def trusted_digests(esp: ESPLoader) -> frozenset[bytes]:
    """The Secure Boot v2 key digests `esp`'s chip has burned and not revoked; none on the ESP32."""
    from espefuse import init_commands

    trusted = set()
    with redirect_stdout(io.StringIO()), init_commands(esp=esp) as commands:
        efuses = commands.efuses
        names = {e.name for e in efuses.efuses}
        for n in range(6):
            if f'KEY_PURPOSE_{n}' not in names:
                break
            slot = _DIGEST_SLOTS.get(str(efuses[f'KEY_PURPOSE_{n}'].get()))
            if slot is None or efuses[f'SECURE_BOOT_KEY_REVOKE{slot}'].get():
                continue
            block = efuses.blocks[efuses.get_index_block_by_name(f'BLOCK_KEY{n}')]
            # espefuse's bitstring reads a block most significant byte first.
            trusted.add(block.get_bitstring().bytes[::-1])
    return frozenset(trusted)


def check_signed(esp: ESPLoader, images: Iterable[tuple[str, bytes]]) -> None:
    """Refuse each named image in `images` that `esp`'s secure boot would not boot."""
    images = list(images)
    if not images:
        return
    if getattr(esp, 'secure_download_mode', False):
        raise RuntimeError(f"{images[0][0]} can't be checked against this device's secure boot: "
                           f"secure download mode keeps its eFuses from being read")
    trusted = trusted_digests(esp)
    if not trusted:
        return
    for name, data in images:
        try:
            signed_by = signers(data)
        except ValueError as e:
            raise RuntimeError(f"{name} can't be checked against this device's secure boot: {e}") from None
        if not trusted.intersection(signed_by):
            raise RuntimeError(f"{name} is not signed by a key this device's secure boot trusts, "
                               f"so it would not boot")
