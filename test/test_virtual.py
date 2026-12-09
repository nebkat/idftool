"""Every device command against a virtual ESP32-S3: an in-memory flash, no hardware.

The flash starts as the committed fixture image (bootloader, partition table, and the v1 app
in `factory`), so commands read and write real partition data and the tests check the bytes.
"""
import hashlib
import re
import zipfile
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from esptool.logger import TemplateLogger
from esptool.targets import ESP32ROM, ESP32S2ROM, ESP32S3ROM
from esp_idf_defs.partitions import PARTITION_TABLE_OFFSET

from conftest import FIXTURES

CHIP = FIXTURES / "esp32s3"
FLASH_SIZE = 0x400000
MAC = bytes.fromhex("7c2c679279c0")

#: Where an ESP image header keeps its chip ID (``esp_image_header_t.chip_id``).
CHIP_ID_FIELD = slice(12, 14)

# From the fixture partition table.
NVS = (0x9000, 0x6000)
OTADATA = (0xf000, 0x2000)
FACTORY = (0x20000, 0x30000)
OTA_0 = (0x50000, 0x30000)
OTA_1 = (0x80000, 0x30000)
STORAGE = (0xb0000, 0x10000)


class VirtualEsp:
    """The part of esptool's ESPLoader that idftool uses, over a bytearray."""

    CHIP_NAME = "ESP32-S3"
    IMAGE_CHIP_ID = 9
    BOOTLOADER_FLASH_OFFSET = 0x0
    ESP_IMAGE_MAGIC = ESP32S3ROM.ESP_IMAGE_MAGIC
    BOOTLOADER_IMAGE = ESP32S3ROM.BOOTLOADER_IMAGE
    FLASH_SIZES = ESP32S3ROM.FLASH_SIZES
    parse_flash_size_arg = ESP32S3ROM.parse_flash_size_arg
    FLASH_SECTOR_SIZE = 0x1000
    secure_download_mode = False
    secure_boot_digests = frozenset()

    def __init__(self, image: bytes):
        self.flash = bytearray(image.ljust(FLASH_SIZE, b"\xff"))
        self.resets = 0
        self.writes = []
        self.reads = []
        self._begin = None

    def region(self, offset, size) -> bytes:
        return bytes(self.flash[offset:offset + size])

    def run_stub(self):
        return self

    def read_flash(self, offset, length, progress_fn=None):
        self.reads.append((offset, length))
        return self.region(offset, length)

    def erase_region(self, offset, size):
        self.flash[offset:offset + size] = b"\xff" * size

    def flash_md5sum(self, address, size):
        return hashlib.md5(self.region(address, size)).hexdigest()

    def read_mac(self, mac_type="BASE_MAC"):
        return MAC

    def get_secure_boot_enabled(self):
        return False

    def hard_reset(self):
        self.resets += 1

    def flash_begin(self, size, offset, **_):
        self._begin = offset

    def flash_block(self, data, seq, **_):
        start = self._begin + seq * len(data)
        self.flash[start:start + len(data)] = data

    def flash_finish(self, *_, **__):
        pass

    def write(self, address, data):
        self.writes.append((address, len(data)))
        self.flash[address:address + len(data)] = data


@pytest.fixture
def esp(monkeypatch):
    import idftool.apps as apps
    import idftool.commands.bundles as bundles
    import idftool.commands.images as images
    import idftool.commands.partition_io as partition_io
    import idftool.commands.table as table
    import idftool.flash as flash
    import idftool.secure_boot as secure_boot
    import idftool.state as state

    device = VirtualEsp((CHIP / "flash-image.bin").read_bytes())
    monkeypatch.setattr(secure_boot, "trusted_digests", lambda esp: esp.secure_boot_digests)

    def write_flash(esp, addr_data, **kwargs):
        if kwargs.get("erase_all"):
            device.erase_region(0, FLASH_SIZE)
        for address, data in addr_data:
            if isinstance(data, str):
                with open(data, "rb") as f:
                    data = f.read()
            device.write(address, data)

    def read_flash(esp, address, size, output):
        with open(output, "wb") as f:
            f.write(device.region(address, size))

    monkeypatch.setattr(state, "detect_chip", lambda port, **_: device)
    for module in (apps, state, flash):
        monkeypatch.setattr(module, "detect_flash_size", lambda esp: "4MB")
    monkeypatch.setattr(flash, "esptool_write_flash", write_flash)
    monkeypatch.setattr(images, "read_flash", read_flash)
    monkeypatch.setattr(partition_io, "read_flash", read_flash)
    monkeypatch.setattr(partition_io, "erase_region",
                        lambda esp, address, size: device.erase_region(address, size))
    return device


@pytest.fixture
def run(esp, tmp_path, monkeypatch):
    """Run an idftool command against the virtual device, in `tmp_path`."""
    from idftool.cli import cli
    import idftool.commands  # noqa: F401  (registers the commands)

    monkeypatch.chdir(tmp_path)

    def invoke(*args, ok=True, stdout_only=False):
        result = CliRunner().invoke(cli, ["-p", "/dev/virtual", *map(str, args)])
        if ok:
            assert result.exit_code == 0, result.output + repr(result.exception)
        else:
            assert result.exit_code != 0, result.output
            # Under GitHub Actions, rich-click colours errors, highlighting option names.
            return re.sub(r"\x1b\[[0-9;]*m", "", result.output) + str(result.exception)
        return result.stdout if stdout_only else result.output

    return invoke


def app(version):
    return (CHIP / f"app-v{version}.bin").read_bytes()


# --- partition table ------------------------------------------------------------------------

def test_list_shows_the_table_and_the_factory_app(run):
    out = run("list")
    assert "factory" in out and "idftool_test 1.0.0" in out
    assert "| ota_0" in out  # plain table, since the output isn't a terminal


def test_dump_table_round_trips(run, tmp_path, esp):
    run("dump-table", "table.bin")
    assert (tmp_path / "table.bin").read_bytes()[:0xc00] == esp.region(0x8000, 0xc00)
    run("dump-table", "table.csv")
    assert "factory" in (tmp_path / "table.csv").read_text()


def test_write_table_writes_the_partition_table(run, esp):
    esp.erase_region(0x8000, 0x1000)
    run("write-table", CHIP / "partition-table.bin")
    assert esp.region(0x8000, 0xc00) == (CHIP / "partition-table.bin").read_bytes()[:0xc00]



# --- flash size -----------------------------------------------------------------------------

#: The fixture table with storage grown to end at 8MB, more than the 4MB virtual flash.
BIG_TABLE = (CHIP / "partitions.csv").read_text().replace(
    "storage,    data, spiffs,   0xb0000,   0x10000", "storage,    data, spiffs,   0xb0000,   0x750000")


@pytest.fixture
def unrecognised_flash(monkeypatch):
    """The flash chip's ID isn't one esptool knows, as with some third-party flash."""
    import idftool.state as state
    monkeypatch.setattr(state, "detect_flash_size", lambda esp: None)


def test_write_table_refuses_a_table_bigger_than_the_flash(run, tmp_path, esp):
    (tmp_path / "big.csv").write_text(BIG_TABLE)
    assert "needs 8.0MB of flash, but the flash is 4MB (detected)" in run(
        "write-table", "big.csv", ok=False)
    assert not esp.writes
    assert "continuing due to --force" in run("write-table", "big.csv", "--force")


def test_reading_a_table_bigger_than_the_flash_warns(run, tmp_path):
    (tmp_path / "big.csv").write_text(BIG_TABLE)
    run("write-table", "big.csv", "--force")
    assert "Warning: Partition table needs 8.0MB" in run("list")


def test_an_unrecognised_flash_falls_back_to_the_bootloader_header(run, tmp_path, esp,
                                                                     unrecognised_flash):
    (tmp_path / "big.csv").write_text(BIG_TABLE)
    assert "the flash is 4MB (from the bootloader header)" in run(
        "write-table", "big.csv", ok=False)


def test_an_unknown_flash_size_blocks_writing_the_table_but_not_reading(run, esp,
                                                                          unrecognised_flash):
    esp.erase_region(0, 0x1000)  # no bootloader header to fall back on
    run("list")
    assert "--flash-size" in run("write-table", CHIP / "partition-table.bin", ok=False)
    assert not esp.writes
    run("--flash-size", "4MB", "write-table", CHIP / "partition-table.bin")
    assert "not checking" in run("write-table", CHIP / "partition-table.bin", "--force")


def test_write_bundle_checks_the_table_fits_before_writing(run, esp, unrecognised_flash):
    esp.erase_region(0, 0x1000)
    bundle("b.zip", {"partition_table.csv": MOVED, "storage.bin": b"x"})
    assert "--flash-size" in run("write-bundle", "b.zip", ok=False)
    assert not esp.writes


def test_dump_image_needs_a_size_when_the_flash_size_is_unknown(run, esp, unrecognised_flash):
    esp.erase_region(0, 0x1000)
    assert "pass --size" in run("dump-image", "x.img", ok=False)
    run("dump-image", "x.img", "--size", 0x1000)


def test_flash_size_must_be_a_size(run):
    assert "is not a flash size" in run("--flash-size", "lots", "list", ok=False)


# --- partition I/O --------------------------------------------------------------------------

def test_read_copies_a_partition(run, tmp_path, esp):
    run("read", "nvs", "nvs.bin")
    assert (tmp_path / "nvs.bin").read_bytes() == esp.region(*NVS)


def test_read_takes_a_slice(run, tmp_path, esp):
    run("read", "factory[0x100:+0x80]", "slice.bin")
    assert (tmp_path / "slice.bin").read_bytes() == esp.region(FACTORY[0] + 0x100, 0x80)


def test_write_puts_a_file_in_a_partition(run, esp):
    run("write", "ota_0", CHIP / "app-v2.bin")
    assert esp.region(OTA_0[0], len(app(2))) == app(2)


def test_write_refuses_a_file_too_big_for_the_partition(run, tmp_path, esp):
    (tmp_path / "big.bin").write_bytes(b"\0" * (STORAGE[1] + 1))
    before = esp.region(*STORAGE)
    run("write", "storage", "big.bin", ok=False)
    assert esp.region(*STORAGE) == before


def test_erase_blanks_a_partition(run, esp):
    run("erase", "nvs")
    assert esp.region(*NVS) == b"\xff" * NVS[1]


def test_view_dumps_hex_and_text(run):
    assert "e9" in run("view", "factory[0:0x10]").lower()
    assert "idftool_test" in run("view", "factory[0x20:0x80]", "-s")


# --- firmware -------------------------------------------------------------------------------

def test_ota_writes_the_next_slot_and_boots_it(run, esp):
    out = run("ota", CHIP / "app-v2.bin")
    assert "to partition 'ota_0'" in out
    assert esp.region(OTA_0[0], len(app(2))) == app(2)
    assert "OTA slot 'ota_0'" in run("get-boot")


def test_a_second_ota_goes_to_the_other_slot(run, esp):
    run("ota", CHIP / "app-v1.bin")
    out = run("ota", CHIP / "app-v2.bin")
    assert "to partition 'ota_1'" in out
    assert "OTA slot 'ota_1'" in run("get-boot")


def test_factory_writes_the_factory_partition_and_clears_otadata(run, esp):
    run("ota", CHIP / "app-v1.bin")
    run("factory", CHIP / "app-v2.bin")
    assert esp.region(FACTORY[0], len(app(2))) == app(2)
    assert esp.region(*OTADATA) == b"\xff" * OTADATA[1]


def test_reflashing_the_same_app_writes_nothing(run, esp):
    out = run("factory", CHIP / "app-v1.bin")  # already in the fixture's factory slot
    assert "already in flash" in out
    assert not [w for w in esp.writes if w[0] == FACTORY[0]]


def test_an_app_for_another_chip_is_refused(run, esp):
    esp.IMAGE_CHIP_ID = 0  # pretend the device is an ESP32
    run("ota", CHIP / "app-v2.bin", ok=False)
    assert esp.region(*OTA_0) == b"\xff" * OTA_0[1]


def test_rewriting_a_partition_writes_nothing(run, tmp_path, esp):
    (tmp_path / "same.bin").write_bytes(esp.region(*STORAGE))
    run("write", "storage", "same.bin")
    assert not esp.writes


def test_an_app_is_refused_as_the_bootloader(esp):
    from idftool.apps import validate_bootloader_binary

    with pytest.raises(RuntimeError, match="is an app, not a bootloader"):
        validate_bootloader_binary(esp, app(1))
    validate_bootloader_binary(esp, (CHIP / "bootloader.bin").read_bytes())


def test_a_bootloader_is_refused_as_an_app(run, esp):
    out = run("write", "ota_0", CHIP / "bootloader.bin", ok=False)
    assert "is a bootloader, not an app. Pass --force" in out
    assert not esp.writes
    bundle("b.zip", {"ota_0.bin": (CHIP / "bootloader.bin").read_bytes()})
    assert "ota_0.bin is a bootloader, not an app" in run("write-bundle", "b.zip", ok=False)
    assert not esp.writes


def test_force_writes_an_image_that_fails_its_check(run, esp):
    out = run("write", "ota_0", CHIP / "bootloader.bin", "--force")
    assert "Warning:" in out and "writing it anyway" in out
    loader = (CHIP / "bootloader.bin").read_bytes()
    assert esp.region(OTA_0[0], len(loader)) == loader


def test_an_app_for_another_chip_is_refused_by_write(run, esp):
    esp.IMAGE_CHIP_ID = 0  # pretend the device is an ESP32
    assert "Chip ID mismatch" in run("write", "ota_0", CHIP / "app-v1.bin", ok=False)


def test_identify_image():
    from idftool.apps import identify_image

    loader = (CHIP / "bootloader.bin").read_bytes()
    assert identify_image(app(1)).kind == "app"
    info = identify_image(loader)
    assert info.kind == "bootloader" and info.bootloader.idf_version.startswith("v6.0")
    assert identify_image(b"\xff" * 64) is None


def test_a_bootloader_for_another_chip_is_refused(run, esp):
    esp.IMAGE_CHIP_ID = 0  # pretend the device is an ESP32
    before = esp.region(0, 0x8000)
    run("write", "bootloader", CHIP / "bootloader.bin", ok=False)
    assert esp.region(0, 0x8000) == before


def test_set_boot_and_clear_boot(run, esp):
    run("ota", CHIP / "app-v1.bin")
    run("ota", CHIP / "app-v2.bin")
    run("set-boot", "ota_0")
    assert "OTA slot 'ota_0'" in run("get-boot")
    run("clear-boot")
    assert esp.region(*OTADATA) == b"\xff" * OTADATA[1]


# --- secure boot ----------------------------------------------------------------------------

@pytest.fixture
def secured(esp, tmp_path):
    from test_secure_boot import digest, signing_key

    key = signing_key(tmp_path)
    esp.secure_boot_digests = frozenset({digest(key)})
    return key


def test_an_app_the_device_would_not_boot_is_refused(run, esp, secured):
    out = run("write", "ota_0", CHIP / "app-v2.bin", ok=False)
    assert "is not signed by a key this device's secure boot trusts" in out
    assert "not signed by a key" in run("ota", CHIP / "app-v2.bin", ok=False)
    bundle("b.zip", {"ota_0.bin": app(2)})
    assert "ota_0.bin is not signed by a key" in run("write-bundle", "b.zip", ok=False)
    assert not esp.writes


def test_an_app_signed_by_a_trusted_key_is_written(run, esp, tmp_path, secured):
    from test_secure_boot import sign

    (tmp_path / "signed.bin").write_bytes(sign(tmp_path, CHIP / "app-v2.bin", secured))
    run("write", "ota_0", "signed.bin")
    assert esp.region(OTA_0[0], 2) == app(2)[:2]


def test_an_app_signed_by_another_key_is_refused(run, esp, tmp_path, secured):
    from test_secure_boot import sign, signing_key

    other = signing_key(tmp_path, "ecdsa256")
    (tmp_path / "signed.bin").write_bytes(sign(tmp_path, CHIP / "app-v2.bin", other))
    assert "not signed by a key" in run("write", "ota_0", "signed.bin", ok=False)


def test_force_writes_an_app_the_device_would_not_boot(run, esp, secured):
    out = run("write", "ota_0", CHIP / "app-v2.bin", "--force")
    assert "Warning:" in out and "not signed by a key" in out
    assert esp.region(OTA_0[0], len(app(2))) == app(2)


def test_firmware_is_refused_in_secure_download_mode(run, esp):
    esp.secure_download_mode = True
    out = run("write", "ota_0", CHIP / "app-v2.bin", ok=False)
    assert "secure download mode keeps its eFuses from being read" in out
    assert not esp.writes


def test_an_image_the_device_would_not_boot_is_refused(run, esp, secured):
    out = run("write-image", CHIP / "flash-image.bin", ok=False)
    assert "The image's bootloader is not signed by a key" in out
    assert not esp.writes


# --- images and bundles ---------------------------------------------------------------------

def test_dump_image_then_write_image_restores_the_flash(run, tmp_path, esp):
    run("dump-image", "backup.img", "--size", 0x100000)
    original = esp.region(0, 0x100000)
    esp.erase_region(0, FLASH_SIZE)
    run("write-image", "backup.img")
    assert esp.region(0, 0x100000) == original


def test_rewriting_the_same_image_with_diff_writes_nothing(run, esp):
    run("write-image", "--no-erase", "--diff", CHIP / "flash-image.bin")
    assert not esp.writes


def test_dump_image_is_named_after_the_chip_and_mac(run, tmp_path):
    run("dump-image", "--size", 0x10000)
    assert [p.name for p in tmp_path.glob("esp32-s3-7c2c679279c0-*.img")]


def test_dump_bundle_then_write_bundle_restores_the_partitions(run, tmp_path, esp):
    run("dump-bundle", "backup.zip")
    names = zipfile.ZipFile(tmp_path / "backup.zip").namelist()
    assert "partition_table.csv" in names and "factory.bin" in names
    original = esp.region(*FACTORY)
    esp.erase_region(*FACTORY)
    run("write-bundle", "backup.zip")
    assert esp.region(*FACTORY) == original


# --- a loader the caller already holds ------------------------------------------------------

@pytest.fixture
def held(esp, monkeypatch):
    """`esp` as a loader the caller already holds: opening a connection of its own fails."""
    import idftool.state as state

    def connect(port, **_):
        raise AssertionError(f"opened a second connection to {port}")

    monkeypatch.setattr(state, "detect_chip", connect)
    esp.serial_port = "virtual"
    esp._port = SimpleNamespace(baudrate=115200)
    return esp


def test_an_attached_state_writes_an_image_through_the_held_loader(held):
    from idftool import State, write_image

    image = (CHIP / "flash-image.bin").read_bytes()
    held.erase_region(0, FLASH_SIZE)
    write_image(State.attached(held), CHIP / "flash-image.bin", erase=False)
    assert held.region(0, len(image)) == image


def for_chip(image: bytes, chip_id: int) -> bytes:
    """An ESP image with an appended SHA-256, rebuilt for another chip: the header's chip ID
    rewritten and the digest recomputed to match."""
    data = bytearray(image)
    data[CHIP_ID_FIELD] = chip_id.to_bytes(2, "little")
    digest = -hashlib.sha256().digest_size
    data[digest:] = hashlib.sha256(data[:digest]).digest()
    return bytes(data)


def image_booting_from_0x1000(tmp_path, chip_id):
    """The fixture image with its bootloader moved to 0x1000, where the ESP32 and ESP32-S2
    boot from, and rebuilt for `chip_id`."""
    loader = for_chip((CHIP / "bootloader.bin").read_bytes(), chip_id)
    image = bytearray((CHIP / "flash-image.bin").read_bytes())
    image[:PARTITION_TABLE_OFFSET] = b"\xff" * PARTITION_TABLE_OFFSET
    offset = ESP32ROM.BOOTLOADER_FLASH_OFFSET
    image[offset:offset + len(loader)] = loader
    path = tmp_path / f"chip-{chip_id}.img"
    path.write_bytes(image)
    return path


@pytest.fixture
def esp32(held):
    """`held` as an ESP32, whose ROM boots from 0x1000 rather than from 0 as the S3's does."""
    held.CHIP_NAME = ESP32ROM.CHIP_NAME
    held.IMAGE_CHIP_ID = ESP32ROM.IMAGE_CHIP_ID
    held.BOOTLOADER_FLASH_OFFSET = ESP32ROM.BOOTLOADER_FLASH_OFFSET
    return held


def test_an_attached_esp32_takes_its_bootloader_from_its_own_offset(esp32, tmp_path):
    from idftool import State, write_image

    image = image_booting_from_0x1000(tmp_path, ESP32ROM.IMAGE_CHIP_ID)
    esp32.erase_region(0, FLASH_SIZE)
    write_image(State.attached(esp32), image, erase=False)
    loader = image.read_bytes()[ESP32ROM.BOOTLOADER_FLASH_OFFSET:PARTITION_TABLE_OFFSET]
    assert esp32.region(ESP32ROM.BOOTLOADER_FLASH_OFFSET, len(loader)) == loader


def test_an_attached_esp32_refuses_an_image_built_for_an_s3(esp32):
    from idftool import State, write_image

    before = esp32.region(0, FLASH_SIZE)
    with pytest.raises(RuntimeError, match="Invalid bootloader"):
        write_image(State.attached(esp32), CHIP / "flash-image.bin", erase=False)
    assert esp32.region(0, FLASH_SIZE) == before


def test_an_attached_esp32_refuses_an_image_built_for_an_esp32s2(esp32, tmp_path):
    from idftool import State, write_image

    image = image_booting_from_0x1000(tmp_path, ESP32S2ROM.IMAGE_CHIP_ID)
    before = esp32.region(0, FLASH_SIZE)
    with pytest.raises(RuntimeError, match="Chip ID mismatch"):
        write_image(State.attached(esp32), image, erase=False)
    assert esp32.region(0, FLASH_SIZE) == before


class Narration(TemplateLogger):
    """An esptool logger that keeps each line, as one forwarding to the caller's own log would."""

    def __init__(self):
        self.lines = []

    def print(self, *args, **kwargs):
        self.lines.append(" ".join(str(a) for a in args))

    def note(self, message):
        self.lines.append(message)

    def warning(self, message):
        self.lines.append(message)

    def error(self, message):
        self.lines.append(message)

    def stage(self, finish=False):
        pass

    def progress_bar(self, *args, **kwargs):
        pass

    def set_verbosity(self, verbosity):
        pass


@pytest.fixture
def narration(monkeypatch):
    """A :class:`Narration` installed as esptool's logger for the length of the test."""
    from esp_pylib.logger import EspLog
    from esptool.logger import log

    monkeypatch.setattr(EspLog, "instance", EspLog.instance)  # put back afterwards
    logger = Narration()
    log.set_logger(logger)
    return logger


def test_an_attached_state_narrates_to_esptools_logger_and_not_stdout(held, narration, capsys,
                                                                   monkeypatch):
    import idftool.flash as flash
    from esptool.logger import log
    from idftool import State, factory, write_image

    fake = flash.esptool_write_flash

    def write_flash(*args, **kwargs):
        log.note("Cannot compress, writing uncompressed")  # as esptool does, mid-write
        return fake(*args, **kwargs)

    monkeypatch.setattr(flash, "esptool_write_flash", write_flash)

    state = State.attached(held)
    write_image(state, CHIP / "flash-image.bin", erase=False)
    factory(state, CHIP / "app-v2.bin")

    assert capsys.readouterr().out == ""
    assert any(line.startswith("Writing image") for line in narration.lines)
    assert any("to partition 'factory'" in line for line in narration.lines)
    assert any("Cannot compress" in line for line in narration.lines)


def test_every_write_through_an_attached_state_keeps_stdout_clean(held, narration, capsys,
                                                              tmp_path, monkeypatch):
    from idftool import (State, clear_boot, erase_partition, ota, set_boot, set_nvs,
                         write_bundle, write_fs, write_nvs, write_partitions, write_table)

    monkeypatch.chdir(tmp_path)
    (tmp_path / "example.csv").write_text(
        "key,type,encoding,value\nconfig,namespace,,\nserial,data,string,SN-0042\n")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "a.txt").write_text("a")

    state = State.attached(held)
    ota(state, CHIP / "app-v2.bin")
    set_boot(state, "ota_0")
    clear_boot(state)
    write_partitions(state, ["ota_1", str(CHIP / "app-v1.bin")])
    erase_partition(state, "ota_1")
    write_nvs(state, "nvs", "example.csv")
    set_nvs(state, args=("nvs", "config:serial=SN-0043"), image_file=None, deletes=(),
            namespace=None, output_file=None, do_rewrite=False, dry_run=False)
    write_fs(state, "storage", "assets", None)
    write_table(state, CHIP / "partitions.csv", force=False)
    write_bundle(state, bundle("b.zip", {"ota_1.bin": app(2)}))

    assert capsys.readouterr().out == ""
    assert narration.lines


def test_an_attached_state_reads_only_what_the_operation_needs(held):
    from idftool import State, factory, write_image

    state = State.attached(held)
    write_image(state, CHIP / "flash-image.bin", erase=False)
    assert held.reads == []  # the table comes from the image

    factory(state, CHIP / "app-v2.bin")
    # The bootloader's description and each sector up to the table, for where it is, then the table.
    assert {offset for offset, _ in held.reads} == set(range(0, PARTITION_TABLE_OFFSET + 1, 0x1000))


# --- NVS and filesystems --------------------------------------------------------------------

def test_dump_bundle_includes_the_bootloader(run, esp):
    run("dump-bundle", "backup.zip")
    with zipfile.ZipFile("backup.zip") as zf:
        assert zf.read("bootloader.bin") == esp.region(0, 0x8000)
    assert "Bootloader: ESP32S3 (offset=0x0)" in run("print-bundle", "-f", "backup.zip")


def test_write_bundle_checks_the_bootloader_before_writing(run, esp):
    run("dump-bundle", "backup.zip")
    esp.IMAGE_CHIP_ID = 0  # pretend the device is an ESP32
    run("write-bundle", "backup.zip", ok=False)
    assert not esp.writes


def bundle(path, entries):
    """Write a bundle ZIP: name → bytes, or a dict for manifest.json."""
    import json
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, json.dumps(data) if isinstance(data, dict) else data)
    return path


TABLE = (CHIP / "partitions.csv").read_text()


def test_an_ota_role_file_writes_the_next_slot_and_boots_it(run, esp):
    bundle("b.zip", {"@ota.bin": app(2)})
    run("write-bundle", "b.zip")
    assert esp.region(OTA_0[0], len(app(2))) == app(2)
    assert "OTA slot 'ota_0'" in run("get-boot")


def test_a_factory_role_file_writes_factory_and_clears_otadata(run, esp):
    run("ota", CHIP / "app-v1.bin")
    bundle("b.zip", {"@factory.bin": app(2)})
    run("write-bundle", "b.zip")
    assert esp.region(FACTORY[0], len(app(2))) == app(2)
    assert esp.region(*OTADATA) == b"\xff" * OTADATA[1]


@pytest.mark.parametrize("entries, message", [
    ({"@ota.bin": app(2), "@factory.bin": app(2)}, "both"),
    ({"@foo.bin": app(2)}, "Unknown role file"),
    ({"@ota.bin": app(2), "ota_1.bin": app(1)}, "may pick it"),
    ({"@factory.bin": app(2), "factory.bin": app(1)}, "by name and by @factory.bin"),
    ({"nope.bin": b"x"}, "'nope' is not a partition"),
    ({"manifest.json": {"ops": [{"op": "frobnicate"}]}}, "op 1: unknown op"),
    ({"manifest.json": {"ops": [{"op": "write", "partition": "storage", "file": "files/x"}]}},
     "'files/x' is not in the bundle"),
    ({"manifest.json": {"chip": "esp32c3", "ops": [{"op": "clear-boot"}]}}, "is for esp32c3"),
    ({"manifest.json": {"ops": [{"op": "set-boot", "partition": "factory"}]}}, "not an OTA app"),
])
def test_a_bad_bundle_is_refused_before_anything_is_written(run, esp, entries, message):
    bundle("b.zip", entries)
    assert message in run("write-bundle", "b.zip", ok=False)
    assert not esp.writes


def test_a_partition_name_may_not_start_with_an_at(run, tmp_path):
    (tmp_path / "t.csv").write_text("@x, data, nvs, 0x9000, 0x6000,\n")
    assert "reserved" in run("print-table", "-f", "t.csv", ok=False)


def test_manifest_ops_run_after_the_files(run, tmp_path, esp):
    (tmp_path / "example.csv").write_text(
        "key,type,encoding,value\ncfg,namespace,,\nchannel,data,string,beta\n")
    run("write-nvs", "nvs", "example.csv")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "old.txt").write_text("old")
    run("write-fs", "storage", "assets")
    run("ota", CHIP / "app-v1.bin")
    esp.writes.clear()

    bundle("b.zip", {"ota_1.bin": app(2), "files/config.json": b'{"a": 1}', "manifest.json": {
        "name": "Test update",
        "chip": "ESP32-S3",
        "ops": [
            {"op": "set-nvs", "set": {"cfg:channel": "stable", "cfg:count": "u8:3"}},
            {"op": "edit-fs", "partition": "storage", "put": {"/config.json": "files/config.json"},
             "delete": ["old.txt"]},
            {"op": "set-boot", "partition": "ota_1"},
        ]}})
    out = run("write-bundle", "b.zip")
    assert "Bundle: Test update" in out
    assert "OTA slot 'ota_1'" in run("get-boot")
    nvs = run("print-nvs", "nvs")
    assert "stable" in nvs and "count" in nvs
    listing = run("print-fs", "storage")
    assert "config.json" in listing and "old.txt" not in listing


def test_erase_and_clear_boot_ops(run, esp):
    run("ota", CHIP / "app-v1.bin")
    bundle("b.zip", {"manifest.json": {"ops": [
        {"op": "erase", "partition": "ota_0"}, {"op": "clear-boot"}]}})
    run("write-bundle", "b.zip")
    assert esp.region(*OTA_0) == b"\xff" * OTA_0[1]
    assert esp.region(*OTADATA) == b"\xff" * OTADATA[1]


def test_a_matching_table_is_not_written(run, esp):
    bundle("b.zip", {"partition_table.csv": TABLE, "storage.bin": b"x"})
    assert "already matches" in run("write-bundle", "b.zip")
    assert not [w for w in esp.writes if w[0] == 0x8000]


MOVED = TABLE.replace("storage,    data, spiffs,   0xb0000", "storage,    data, spiffs,   0xc0000")


def test_a_differing_table_is_written_by_default(run, esp):
    bundle("b.zip", {"partition_table.csv": MOVED})
    out = run("write-bundle", "b.zip")
    assert "storage: moved 0xb0000 → 0xc0000" in out
    assert [w for w in esp.writes if w[0] == 0x8000]


def test_require_refuses_a_differing_table(run, esp):
    bundle("b.zip", {"partition_table.csv": MOVED, "manifest.json": {"table": "require",
                                                                     "ops": [{"op": "clear-boot"}]}})
    assert "different from the one this bundle requires" in run("write-bundle", "b.zip", ok=False)
    assert not esp.writes


def test_require_used_keeps_a_layout_that_differs_elsewhere(run, esp):
    bundle("b.zip", {"partition_table.csv": MOVED, "ota_0.bin": app(1), "manifest.json": {
        "table": "require", "partition_table_match": "used"}})
    assert "the device's is kept" in run("write-bundle", "b.zip")
    assert not [w for w in esp.writes if w[0] == 0x8000]
    assert esp.region(OTA_0[0], len(app(1))) == app(1)


def test_require_used_refuses_a_layout_that_differs_where_it_writes(run, esp):
    bundle("b.zip", {"partition_table.csv": MOVED, "storage.bin": b"x", "manifest.json": {
        "table": "require", "partition_table_match": "used"}})
    assert "differs where this bundle writes" in run("write-bundle", "b.zip", ok=False)


def test_ask_needs_an_answer(run, esp):
    from click.testing import CliRunner
    from idftool.cli import cli

    bundle("b.zip", {"partition_table.csv": MOVED, "manifest.json": {"table": "ask",
                                                                     "ops": [{"op": "clear-boot"}]}})
    assert "pass -y" in run("write-bundle", "b.zip", ok=False)
    assert not esp.writes
    result = CliRunner().invoke(cli, ["-y", "-p", "/dev/virtual", "write-bundle", "b.zip"])
    assert result.exit_code == 0, result.output
    assert [w for w in esp.writes if w[0] == 0x8000]


def test_create_bundle_with_a_role_file_and_a_manifest(run_offline, tmp_path):
    import json
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "config.json").write_text("{}")
    (tmp_path / "manifest.json").write_text(json.dumps({"ops": [
        {"op": "edit-fs", "partition": "storage", "put": {"/config.json": "files/config.json"}}]}))
    out = tmp_path / "b.zip"
    run_offline(f"--partition-table-file {CHIP / 'partitions.csv'} create-bundle -o {out} "
                f"--manifest {tmp_path / 'manifest.json'} @ota {CHIP / 'app-v2.bin'}")
    with zipfile.ZipFile(out) as zf:
        assert sorted(zf.namelist()) == ["@ota.bin", "files/config.json", "manifest.json"]


def test_print_bundle_without_a_table(run_offline, tmp_path):
    bundle(tmp_path / "b.zip", {"@ota.bin": app(2), "manifest.json": {
        "name": "Field update", "ops": [{"op": "clear-boot"}]}})
    out = run_offline(f"print-bundle -f {tmp_path / 'b.zip'}")
    assert "Name: Field update" in out
    assert "Partition table: none, uses the device's" in out
    assert "Write @ota.bin to the next OTA slot" in out
    assert "Clear the OTA selection" in out
    assert "2.0.0" in out


def test_bundle_sets_nvs_from_a_csv(run, tmp_path, esp):
    (tmp_path / "example.csv").write_text(
        "key,type,encoding,value\nconfig,namespace,,\nserial,data,string,SN-0042\n"
        "keep,data,u8,1\n")
    run("write-nvs", "nvs", "example.csv")
    csv = ("key,type,encoding,value\nconfig,namespace,,\nserial,data,string,SN-0050\n"
           "cert,file,binary,nvs/cert.der\n")
    bundle("b.zip", {"nvs/keys.csv": csv, "nvs/cert.der": b"\xca\xfe",
                     "manifest.json": {"ops": [{"op": "set-nvs", "file": "nvs/keys.csv"}]}})
    assert "keys from nvs/keys.csv" in run("print-bundle", "-f", "b.zip")
    run("write-bundle", "b.zip")
    assert run("get-nvs", "nvs", "config:serial", "config:keep", "config:cert",
               stdout_only=True).splitlines() == ["SN-0050", "1", "cafe"]


def test_nvs_on_the_device(run, tmp_path, esp):
    (tmp_path / "example.csv").write_text(
        "key,type,encoding,value\nconfig,namespace,,\nserial,data,string,SN-0042\n")
    run("write-nvs", "nvs", "example.csv")
    # stdout holds just the value; the rest goes to stderr.
    assert run("get-nvs", "nvs", "config:serial", stdout_only=True) == "SN-0042\n"
    run("set-nvs", "nvs", "config:serial=SN-0043")
    assert "SN-0043" in run("print-nvs", "nvs")
    run("read-nvs", "nvs", "back.csv")
    assert "SN-0043" in (tmp_path / "back.csv").read_text()


KEY = bytes(range(32)).hex()


def test_encrypted_nvs_on_the_device(run, tmp_path, esp):
    (tmp_path / "example.csv").write_text(
        "key,type,encoding,value\nconfig,namespace,,\nserial,data,string,SN-0042\n")
    run("write-nvs", "nvs", "example.csv", "--hmac-key", KEY)
    assert b"SN-0042" not in esp.region(*NVS)
    assert "looks encrypted; pass --hmac-key" in run("print-nvs", "nvs", ok=False)
    assert "does not decrypt" in run("print-nvs", "nvs", "--hmac-key", "00" * 32, ok=False)
    run("set-nvs", "nvs", "config:serial=SN-0043", "--hmac-key", KEY)
    assert run("get-nvs", "nvs", "config:serial", "--hmac-key", KEY,
               stdout_only=True) == "SN-0043\n"

    bundle("b.zip", {"manifest.json": {"ops": [{"op": "set-nvs", "set": {"config:serial": "SN-0044"}}]}})
    esp.writes.clear()
    assert "pass --hmac-key" in run("write-bundle", "b.zip", ok=False)
    assert not esp.writes
    run("write-bundle", "b.zip", "--hmac-key", KEY)
    run("read-nvs", "nvs", "back.csv", "--hmac-key", KEY)
    assert "SN-0044" in (tmp_path / "back.csv").read_text()


def test_encrypted_nvs_files(run_offline, tmp_path):
    (tmp_path / "example.csv").write_text(
        "key,type,encoding,value\nconfig,namespace,,\nserial,data,string,SN-0042\n")
    image = tmp_path / "nvs.bin"
    run_offline(f"create-nvs {tmp_path / 'example.csv'} -o {image} --size 0x6000 --hmac-key {KEY}")
    run_offline(f"set-nvs -f {image} config:serial=SN-0043 --hmac-key {KEY}")
    run_offline(f"extract-nvs -f {image} {tmp_path / 'out.csv'} --hmac-key {KEY}")
    assert "SN-0043" in (tmp_path / "out.csv").read_text()


def test_filesystem_on_the_device(run, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "config.json").write_text('{"a": 1}')
    run("write-fs", "storage", "assets")
    assert "config.json" in run("print-fs", "storage")
    run("read-fs", "storage", "out")
    assert (tmp_path / "out" / "config.json").read_text() == '{"a": 1}'


# --- discovery ------------------------------------------------------------------------------

def test_devices_lists_ports_and_probes_them(monkeypatch):
    from click.testing import CliRunner

    import idftool.commands.misc as misc
    from idftool.cli import cli

    port = type("Port", (), dict(device="/dev/jtag", vid=0x303A, pid=0x1001,
                                 serial_number="7C:2C:67:92:79:C0", location="1-1.4",
                                 description="", product=None))()
    monkeypatch.setattr(misc, "get_port_list", lambda: [port])
    monkeypatch.setattr(misc, "probe_port", lambda device, baud, identify=None: {
        "port": device, "chip": "ESP32-S3", "mac": "7c:2c:67:92:79:c0", "identity": None,
        "error": None})

    out = CliRunner().invoke(cli, ["ports"]).output
    assert "ESP USB-Serial/JTAG" in out and "7C:2C:67:92:79:C0" in out
    out = CliRunner().invoke(cli, ["devices", "--probe"]).output
    assert "ESP32-S3" in out and "7c:2c:67:92:79:c0" in out
    assert "Device" not in out


def test_probe_defaults_to_env_and_no_probe_overrides(monkeypatch):
    from click.testing import CliRunner

    import idftool.commands.misc as misc
    from idftool.cli import cli

    seen = []
    monkeypatch.setattr(misc, "list_devices", lambda state, probe: seen.append(probe))
    env = {"IDFTOOL_PROBE": "1"}
    for args, probe in ([["devices"], True], [["--no-probe", "devices"], False],
                        [["devices", "--no-probe"], False]):
        seen.clear()
        CliRunner().invoke(cli, args, env=env)
        assert seen == [probe], args


def test_devices_probe_shows_what_a_plugin_names_the_device(monkeypatch):
    import idftool.commands.misc as misc
    import idftool.plugins as plugins
    from idftool.cli import cli

    port = type("Port", (), dict(device="/dev/jtag", vid=0x303A, pid=0x1001,
                                 serial_number="7C:2C:67:92:79:C0", location="1-1.4",
                                 description="", product=None))()
    monkeypatch.setattr(misc, "get_port_list", lambda: [port])
    monkeypatch.setattr(plugins, "_loaded", [("board", lambda esp: "Harvest Controller v3")])
    monkeypatch.setattr(misc, "probe_port", lambda device, baud, identify=None: {
        "port": device, "chip": "ESP32-S3", "mac": "7c:2c:67:92:79:c0",
        "identity": identify(None), "error": None})

    out = CliRunner().invoke(cli, ["devices", "--probe"]).output
    assert "Device" in out and "Harvest Controller v3" in out


def test_enter_bootloader_waits_for_the_port(monkeypatch):
    import idftool.commands.misc as misc
    from idftool.cli import cli

    seen = []
    monkeypatch.setattr(misc.os.path, "exists", lambda path: True)
    monkeypatch.setattr(misc, "detect_chip", lambda port, **_: seen.append(port) or VirtualEsp(b""))
    out = CliRunner().invoke(cli, ["-p", "/dev/virtual", "enter-bootloader"]).output
    assert seen == ["/dev/virtual"] and "In download mode: ESP32-S3" in out


@pytest.mark.parametrize("port", ["COM11", "rfc2217://bay-01:4000"])
def test_enter_bootloader_finds_a_port_that_is_not_a_path(monkeypatch, port):
    import idftool.commands.misc as misc
    from idftool.cli import cli

    seen = []
    monkeypatch.setattr(misc, "get_port_names", lambda: ["COM11"])
    monkeypatch.setattr(misc, "detect_chip", lambda port, **_: seen.append(port) or VirtualEsp(b""))
    out = CliRunner().invoke(cli, ["-p", port, "enter-bootloader"]).output
    assert seen == [port] and "In download mode: ESP32-S3" in out


# --- app-info -------------------------------------------------------------------------------

def test_app_info_describes_a_binary():
    from idftool.cli import cli

    out = CliRunner().invoke(cli, ["app-info", "-f", str(CHIP / "app-v1.bin")]).output
    assert "idftool_test" in out and "1.0.0" in out and "ESP32S3" in out


def test_app_info_describes_a_bootloader():
    from idftool.cli import cli

    out = CliRunner().invoke(cli, ["app-info", "-f", str(CHIP / "bootloader.bin")]).output
    assert "Bootloader: ESP32S3 (offset=0x0)" in out


def test_app_info_refuses_a_non_app(tmp_path):
    from idftool.cli import cli

    (tmp_path / "junk.bin").write_bytes(b"\xff" * 64)
    assert CliRunner().invoke(cli, ["app-info", "-f", str(tmp_path / "junk.bin")]).exit_code


# --- the device picker ----------------------------------------------------------------------

@pytest.fixture
def picker(monkeypatch):
    """Drive the device picker with keystrokes: two ESP ports and an adapter port."""
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    import idftool.ports as ports

    def port(device, vid, pid, serial):
        return type("Port", (), dict(device=device, vid=vid, pid=pid, serial_number=serial,
                                     description="", product=None))()

    listed = [port("/dev/jtag0", 0x303A, 0x1001, "7C:2C:67:92:79:C0"),
              port("/dev/jtag1", 0x303A, 0x1001, "B8:F8:62:49:EA:14"),
              port("/dev/bridge", 0x067B, 0x23C3, "DPEDf103Y23")]
    probed = []
    monkeypatch.setattr(ports.serial_ports, "get_port_list", lambda: listed)
    monkeypatch.setattr(ports, "held_reason", lambda port: None)
    monkeypatch.setattr(ports, "probe_port", lambda port, baud, identify=None: (
        probed.append(port) or {"port": port, "chip": "ESP32-S3", "mac": "7c:2c:67:92:79:c0",
                                "identity": None, "error": None}))
    monkeypatch.setattr(ports.sys.stdin, "isatty", lambda: True, raising=False)

    def pick(keys, **kwargs):
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            pipe.send_text(keys)
            return ports.select_device(115200, **kwargs)

    pick.probed = probed
    return pick


def test_the_picker_chooses_without_connecting(picker):
    found = picker("\r")
    assert found["port"] == "/dev/jtag0" and found["mac"] == "7c:2c:67:92:79:c0"
    assert picker.probed == []


def test_the_picker_moves_down(picker):
    assert picker("\x1b[B\x1b[B\r")["port"] == "/dev/bridge"


def test_p_probes_only_the_highlighted_port(picker):
    found = picker("p\r")
    assert picker.probed == ["/dev/jtag0"]
    assert found["chip"] == "ESP32-S3"


def test_probe_connects_to_every_port(picker):
    picker("\r", probe=True)
    assert sorted(picker.probed) == ["/dev/bridge", "/dev/jtag0", "/dev/jtag1"]


def test_identify_probes_every_port_unless_probe_is_false(picker):
    picker("\r", identify=lambda esp: None)
    assert sorted(picker.probed) == ["/dev/bridge", "/dev/jtag0", "/dev/jtag1"]
    picker.probed.clear()
    picker("\r", identify=lambda esp: None, probe=False)
    assert picker.probed == []


def test_r_refreshes_and_q_quits(picker):
    import rich_click as click

    assert picker("r\r")["port"] == "/dev/jtag0"
    with pytest.raises(click.exceptions.Abort):
        picker("q")


def test_the_cursor_starts_on_the_default_port(picker):
    assert picker("\r", default="/dev/bridge")["port"] == "/dev/bridge"
    # A default no longer listed starts at the top.
    assert picker("\r", default="/dev/gone")["port"] == "/dev/jtag0"


def test_quit_can_be_left_out(picker):
    """Without it q does nothing, and Refresh is the last row: one more down wraps to the
    first port, where the Quit row would have been."""
    assert picker("q\r", allow_quit=False)["port"] == "/dev/jtag0"
    past_refresh = "\x1b[B" * 5 + "\r"  # three ports, manual, refresh, then one more
    assert picker(past_refresh, allow_quit=False)["port"] == "/dev/jtag0"


def test_list_ports_chooses_what_is_offered(picker):
    """The adapter port left out, the cursor's second row is the manual entry."""
    import idftool.ports as ports

    only_jtag = lambda: [p for p in ports.serial_ports.get_port_list() if "jtag" in p.device]  # noqa: E731
    assert picker("\x1b[B\x1b[B\r/dev/typed\r", list_ports=only_jtag)["port"] == "/dev/typed"


def test_back_returns_none(picker):
    assert picker("\x1b[D", allow_back=True) is None
    back_row = "\x1b[B" * 5 + "\r"  # three ports, manual, refresh, then Back
    assert picker(back_row, allow_back=True) is None


def test_left_does_nothing_without_back(picker):
    assert picker("\x1b[D\r")["port"] == "/dev/jtag0"


def test_a_held_port_is_shown_and_refused(picker, monkeypatch):
    import rich_click as click

    import idftool.ports as ports

    monkeypatch.setattr(ports, "held_reason", lambda port: "held by idf.py (pid 1)")
    with pytest.raises(click.ClickException, match="held by idf.py"):
        picker("\r")


def test_no_device_is_offered_only_when_asked(picker):
    none = "\x1b[B" * 3 + "\r"  # past the three ports
    assert picker(none, allow_none=True) == {"port": None}
    # Without it, the same keys land on "Enter a port manually…".
    assert picker(none + "/dev/typed\r")["port"] == "/dev/typed"


# --- idf.py ---------------------------------------------------------------------------------

@pytest.mark.parametrize("args, needed", [
    (["build"], False),
    (["menuconfig"], False),
    (["-C", "project", "build", "size"], False),
    (["dfu-flash"], False),
    (["efuse-common-table"], False),
    (["flash"], True),
    (["build", "flash", "monitor"], True),
    (["app-flash"], True),
    (["storage-flash"], True),
    (["erase_flash"], True),
    (["efuse-summary"], True),
    (["read-otadata"], True),
])
def test_idf_py_asks_only_for_actions_that_need_a_device(args, needed):
    from idftool.commands.misc import idf_py_needs_device

    assert idf_py_needs_device(args) is needed


@pytest.fixture
def idf_py(monkeypatch):
    """Run the idf.py command; returns what idf.py would have been run with."""
    import idftool.commands.misc as misc
    from idftool.cli import cli

    ran = []
    monkeypatch.setattr(misc, "_idf_py", lambda: ["idf.py"])
    monkeypatch.setattr(misc, "_exec", ran.append)

    def invoke(*args, port=None):
        import idftool.state as state

        monkeypatch.setattr(state.State, "resolve_port", lambda self, allow_none=False: port)
        ran.clear()
        result = CliRunner().invoke(cli, list(args))
        assert result.exit_code == 0, result.output + repr(result.exception)
        return ran[0]

    return invoke


def test_idf_py_adds_the_chosen_port(idf_py):
    assert idf_py("idf.py", "flash", "monitor", port="/dev/a") == \
        ["idf.py", "-p", "/dev/a", "flash", "monitor"]


def test_idf_py_passes_through_when_no_device_is_needed_or_chosen(idf_py):
    assert idf_py("idf.py", "build", port="/dev/a") == ["idf.py", "build"]
    assert idf_py("idf.py", "flash", port=None) == ["idf.py", "flash"]


def test_idf_py_keeps_a_port_it_was_given(idf_py):
    assert idf_py("idf.py", "-p", "/dev/b", "flash", port="/dev/a") == \
        ["idf.py", "-p", "/dev/b", "flash"]


def test_idf_py_is_given_b_only_when_idftool_was(idf_py):
    assert idf_py("-b", "921600", "idf.py", "flash", port="/dev/a") == \
        ["idf.py", "-b", "921600", "-p", "/dev/a", "flash"]
    assert idf_py("-b", "921600", "idf.py", "-b", "460800", "flash", port="/dev/a") == \
        ["idf.py", "-p", "/dev/a", "-b", "460800", "flash"]
    assert idf_py("idf.py", "flash", port="/dev/a") == ["idf.py", "-p", "/dev/a", "flash"]


def test_monitor_is_given_b_only_when_idftool_was(monkeypatch):
    import sys

    import idftool.state as state
    from esp_idf_monitor import idf_monitor
    from idftool.cli import cli

    seen = []
    monkeypatch.setattr(idf_monitor, "main", lambda: seen.append(sys.argv[1:]))
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(state.State, "resolve_port", lambda self, allow_none=False: "/dev/a")
    for args in (["-b", "921600", "monitor"], ["monitor"], ["-b", "115200", "monitor"]):
        assert CliRunner().invoke(cli, args).exit_code == 0
    assert seen == [["--baud", "921600", "--port", "/dev/a"], ["--port", "/dev/a"],
                    ["--baud", "115200", "--port", "/dev/a"]]


@pytest.mark.parametrize("name", ["esp-idf-monitor", "idf-monitor"])
def test_monitor_aliases(monkeypatch, name):
    import sys

    import idftool.state as state
    from esp_idf_monitor import idf_monitor
    from idftool.cli import cli

    seen = []
    monkeypatch.setattr(idf_monitor, "main", lambda: seen.append(sys.argv[1:]))
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(state.State, "resolve_port", lambda self, allow_none=False: "/dev/a")
    assert CliRunner().invoke(cli, [name, "--timestamps"]).exit_code == 0
    assert seen == [["--port", "/dev/a", "--timestamps"]]


def test_idf_py_passes_help_through(idf_py):
    assert idf_py("idf.py", "--help") == ["idf.py", "--help"]


# --- create-bundle --from-build ---------------------------------------------------------------

def build_dir(tmp_path, extra=None):
    """An ESP-IDF build directory over the fixtures, as `idf.py build` lays one out: the v1 app
    in factory, plus `extra` flash_files (offset → name → bytes)."""
    import json
    build = tmp_path / "build"
    (build / "bootloader").mkdir(parents=True)
    (build / "partition_table").mkdir()
    (build / "bootloader" / "bootloader.bin").write_bytes((CHIP / "bootloader.bin").read_bytes())
    (build / "partition_table" / "partition-table.bin").write_bytes(
        (CHIP / "partition-table.bin").read_bytes())
    (build / "idftool_test.bin").write_bytes((CHIP / "app-v1.bin").read_bytes())
    roles = {"bootloader": (0x0, "bootloader/bootloader.bin"),
             "partition-table": (0x8000, "partition_table/partition-table.bin"),
             "app": (FACTORY[0], "idftool_test.bin")}
    flash_files = {f"{offset:#x}": file for offset, file in roles.values()}
    for offset, (name, data) in (extra or {}).items():
        (build / name).write_bytes(data)
        flash_files[f"{offset:#x}"] = name
    (build / "flasher_args.json").write_text(json.dumps({
        "flash_files": flash_files,
        **{role: {"offset": f"{offset:#x}", "file": file} for role, (offset, file) in roles.items()},
        "extra_esptool_args": {"chip": "esp32s3"},
    }))
    (build / "project_description.json").write_text(json.dumps({
        "project_name": "idftool_test", "project_version": "1.0.0", "target": "esp32s3"}))
    return build


def manifest_of(path):
    import json
    with zipfile.ZipFile(path) as zf:
        return json.loads(zf.read("manifest.json"))


def test_a_reflash_bundle_from_a_build_does_what_its_merged_image_does(run, tmp_path, esp):
    image = (CHIP / "flash-image.bin").read_bytes()  # the build's merged image
    for offset, size in (NVS, OTADATA, (0x11000, 0x1000), FACTORY, OTA_0, STORAGE):
        esp.flash[offset:offset + size] = b"\x5a" * size  # a device that has been in use

    run("create-bundle", "-o", "r.zip", "--from-build", build_dir(tmp_path))
    with zipfile.ZipFile(tmp_path / "r.zip") as zf:
        assert zf.namelist() == ["partition_table.bin", "bootloader.bin", "@factory.bin",
                                 "manifest.json"]
    assert manifest_of(tmp_path / "r.zip") == {
        "name": "idftool_test 1.0.0 (reflash)",
        "description": "Partition table, bootloader, app; erases nvs, phy_init — "
                       "the same result as the merged image",
        "chip": "esp32s3",
        "partition_table_offset": "0x8000",
        "ops": [{"op": "erase", "partition": "nvs"}, {"op": "erase", "partition": "phy_init"}],
    }

    run("write-bundle", "r.zip")
    assert esp.region(0, len(image)) == image
    # Past the merged image's end, it leaves the device alone, as the image would.
    assert esp.region(*STORAGE) == b"\x5a" * STORAGE[1]
    assert esp.region(*OTA_0) == b"\x5a" * OTA_0[1]


def test_a_reflash_bundle_writes_the_builds_other_images_by_partition(run, tmp_path):
    spiffs = b"\x01" * 0x800
    build = build_dir(tmp_path, {STORAGE[0]: ("storage.bin", spiffs), 0xc0000: ("stray.bin", b"x")})
    out = run("create-bundle", "-o", "r.zip", "--from-build", build)
    assert "stray.bin at 0xc0000 starts no partition" in out
    with zipfile.ZipFile(tmp_path / "r.zip") as zf:
        assert zf.read("storage.bin") == spiffs
        assert "stray.bin" not in zf.namelist()
    manifest = manifest_of(tmp_path / "r.zip")
    # storage is written, not erased; app slots are never erased.
    assert manifest["ops"] == [{"op": "erase", "partition": "nvs"},
                               {"op": "erase", "partition": "phy_init"}]
    assert manifest["description"].startswith("Partition table, bootloader, app, storage;")


def test_a_factory_bundle_from_a_build_is_the_app_alone(run, tmp_path):
    run("create-bundle", "-o", "f.zip", "--from-build", build_dir(tmp_path), "--kind", "factory",
        "--name", "Combine 3 fix", "--description", "Header angle fix for combine 3")
    with zipfile.ZipFile(tmp_path / "f.zip") as zf:
        assert zf.namelist() == ["@factory.bin", "manifest.json"]
        assert zf.read("@factory.bin") == (CHIP / "app-v1.bin").read_bytes()
    assert manifest_of(tmp_path / "f.zip") == {
        "name": "Combine 3 fix", "description": "Header angle fix for combine 3",
        "chip": "esp32s3"}


@pytest.mark.parametrize("args, message", [
    (["--from-build", "{build}", "factory", "x.bin"], "--from-build takes no"),
    (["--kind", "factory", "@factory", str(CHIP / "app-v1.bin")], "--kind needs --from-build"),
    ([], "Give PARTITION FILENAME pairs, or --from-build"),
    (["--from-build", "{empty}"], "has no flasher_args.json"),
])
def test_create_bundle_from_build_refuses(run, tmp_path, args, message):
    build = build_dir(tmp_path)
    (tmp_path / "empty").mkdir()
    out = run("create-bundle", "-o", "b.zip",
              *(a.format(build=build, empty=tmp_path / "empty") for a in args), ok=False)
    assert message in out


def test_name_names_a_bundle_of_pairs(run_offline, tmp_path):
    out = tmp_path / "b.zip"
    run_offline(["--partition-table-file", CHIP / "partitions.csv", "create-bundle", "-o", out,
                 "--name", "Field fix", "--description", "For combine 3", "@factory",
                 CHIP / "app-v2.bin"])
    assert manifest_of(out) == {"name": "Field fix", "description": "For combine 3"}
    assert "Name: Field fix" in run_offline(f"print-bundle -f {out}")


def test_name_replaces_the_name_a_manifest_gives(run_offline, tmp_path):
    import json
    (tmp_path / "manifest.json").write_text(json.dumps({
        "name": "Old", "description": "Keeps", "ops": [{"op": "clear-boot"}]}))
    out = tmp_path / "b.zip"
    run_offline(f"--partition-table-file {CHIP / 'partitions.csv'} create-bundle -o {out} "
                f"--manifest {tmp_path / 'manifest.json'} --name New "
                f"@ota {CHIP / 'app-v2.bin'}")
    assert manifest_of(out) == {"name": "New", "description": "Keeps", "ops": [{"op": "clear-boot"}]}


def test_description_alone_keeps_the_name_a_manifest_gives(run_offline, tmp_path):
    import json
    (tmp_path / "manifest.json").write_text(json.dumps({"name": "Kept", "description": "Old"}))
    out = tmp_path / "b.zip"
    run_offline(["--partition-table-file", CHIP / "partitions.csv", "create-bundle", "-o", out,
                 "--manifest", tmp_path / "manifest.json", "--description", "New words",
                 "@ota", CHIP / "app-v2.bin"])
    assert manifest_of(out) == {"name": "Kept", "description": "New words"}


# --- Where the bootloader records the partition table ------------------------------------------

def recording(image: bytes, table_offset: int, recorded: int) -> bytes:
    """`image` with its table moved to `table_offset`, and its bootloader recording `recorded` where
    ESP-IDF puts it (esp-idf#19102 https://github.com/espressif/esp-idf/pull/19102)."""
    moved = bytearray(image)
    moved[table_offset:table_offset + 0xC00] = image[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + 0xC00]
    moved[PARTITION_TABLE_OFFSET:PARTITION_TABLE_OFFSET + 0xC00] = b"\xff" * 0xC00
    moved[0x20 + 64:0x20 + 68] = recorded.to_bytes(4, "little")
    return bytes(moved)


def test_a_stock_bootloader_records_no_table_offset():
    from idftool.apps import BootloaderDescription
    image = (CHIP / "flash-image.bin").read_bytes()
    assert BootloaderDescription.from_bytes_or_none(image[0x20:]).partition_table_offset == 0


def test_the_table_is_read_where_the_devices_bootloader_records_it(run, esp):
    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0x12000)
    assert "phy_init" in run("print-table")


def test_an_explicit_table_offset_is_read_with_a_warning(run, esp):
    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0x12000)
    out = run("--partition-table-offset", "0x8000", "print-table", ok=False)
    assert ("--partition-table-offset puts the partition table at 0x8000, but the bootloader records "
            "0x12000; reading 0x8000") in out
    assert "No partition table in the device at offset 0x8000: the flash there is erased" in out


def test_an_explicit_table_offset_the_bootloader_records_is_not_warned_about(run, esp):
    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0x12000)
    out = run("--partition-table-offset", "0x12000", "print-table")
    assert "phy_init" in out and "Warning" not in out


def test_a_table_is_not_written_where_the_bootloader_would_not_find_it(run, esp, tmp_path):
    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0x12000)
    (tmp_path / "t.csv").write_text("nvs, data, nvs, 0x13000, 0x6000,\n")
    out = run("--partition-table-offset", "0x8000", "write-table", "t.csv", ok=False)
    assert "but the bootloader records 0x12000, so it would not find the table there" in out
    assert esp.region(0x8000, 2) == b"\xff\xff"
    run("--partition-table-offset", "0x8000", "write-table", "t.csv", "--force")
    assert esp.region(0x8000, 2) == b"\xaa\x50"


def test_a_table_whose_own_row_the_bootloader_does_not_record_is_not_written(run, esp, tmp_path):
    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0x12000)
    (tmp_path / "t.csv").write_text("part_table, partition_table, primary, 0x8000, 0x1000,\n"
                                    "nvs, data, nvs, 0x13000, 0x6000,\n")
    run("create-table", "t.csv", "t.bin")  # a binary table keeps its row where it was made
    out = run("write-table", "t.bin", ok=False)
    assert "The table's part_table row puts the partition table at 0x8000, but the bootloader records 0x12000" in out


def test_an_image_is_not_written_with_its_table_where_its_bootloader_would_not_find_it(run, tmp_path):
    image = (CHIP / "flash-image.bin").read_bytes()
    (tmp_path / "moved.bin").write_bytes(recording(image, 0x12000, 0x12000))
    out = run("--partition-table-offset", "0x8000", "write-image", tmp_path / "moved.bin", ok=False)
    assert "but the bootloader records 0x12000, so it would not find the table there" in out


def test_without_a_recorded_offset_the_table_is_looked_for(run, esp):
    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0)
    assert "No partition table in the first 128 KiB of the device" in run("print-table", ok=False)


def test_a_recorded_offset_that_cannot_be_a_table_is_refused(run, esp):
    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0x12001)
    assert "records partition table offset 0x12001, which can't be one" in run("print-table", ok=False)


def test_a_caller_with_its_own_connection_finds_the_table_where_the_bootloader_records_it(esp):
    """partition_table_offset is for a tool that drives its own ESPLoader, such as esp-dut."""
    from idftool import partition_table_offset
    from idftool.apps import forget_device_partition_table_offset

    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0x12000)
    assert partition_table_offset(esp) == 0x12000

    forget_device_partition_table_offset(esp)
    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0)
    assert partition_table_offset(esp) == PARTITION_TABLE_OFFSET


def test_a_caller_with_its_own_connection_reads_the_bootloader_once(esp):
    from idftool import partition_table_offset

    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0x12000)
    partition_table_offset(esp)
    reads = len(esp.reads)
    assert partition_table_offset(esp) == 0x12000
    assert len(esp.reads) == reads


def test_a_caller_with_its_own_connection_is_refused_an_offset_that_cannot_be_a_table(esp):
    from idftool import partition_table_offset

    esp.flash[:] = recording(bytes(esp.flash), 0x12000, 0x12001)
    with pytest.raises(RuntimeError, match="0x12001, which can't be one"):
        partition_table_offset(esp)


def test_an_image_is_read_where_its_own_bootloader_records_its_table(run, tmp_path):
    image = (CHIP / "flash-image.bin").read_bytes()
    (tmp_path / "moved.bin").write_bytes(recording(image, 0x12000, 0x12000))
    (tmp_path / "unrecorded.bin").write_bytes(recording(image, 0x12000, 0))
    assert "phy_init" in run("print-image", "-f", tmp_path / "moved.bin")
    out = run("print-image", "-f", tmp_path / "unrecorded.bin", ok=False)
    assert "No partition table in the first 128 KiB of the image" in out


def test_the_devices_bootloader_is_read_once_until_idftool_writes_over_it(held):
    from idftool import State
    from idftool.flash import write_flash

    held.flash[:] = recording(bytes(held.flash), 0x12000, 0x12000)
    state = State.attached(held)
    assert state.table_offset() == state.table_offset() == 0x12000
    assert [offset for offset, _ in held.reads].count(0x0) == 1

    write_flash(esp=held, addr_data=[(0x0, recording(bytes(held.flash), 0x12000, 0)[:0x1000])])
    assert state.table_offset() == PARTITION_TABLE_OFFSET


def test_a_recorded_offset_past_the_end_of_flash_is_refused(run, esp):
    esp.flash[:] = recording(bytes(esp.flash), 0x12000, FLASH_SIZE)
    assert "which can't be one" in run("print-table", ok=False)


def test_a_bundle_s_table_goes_where_its_bootloader_records_it(run, esp):
    bootloader = recording(bytes(esp.flash), 0x12000, 0x12000)[:0x8000]
    table = "nvs, data, nvs, 0x13000, 0x6000,\nfactory, app, factory, 0x20000, 0x30000,\n"
    bundle("b.zip", {"bootloader.bin": bootloader, "partition_table.csv": table})
    run("-y", "write-bundle", "b.zip", "--force")  # the patched description breaks its checksum
    assert esp.region(0x12000, 2) == b"\xaa\x50"


def test_a_bundle_s_table_is_not_written_where_its_bootloader_would_not_find_it(run, esp):
    bootloader = recording(bytes(esp.flash), 0x12000, 0x12000)[:0x8000]
    table = "nvs, data, nvs, 0x13000, 0x6000,\nfactory, app, factory, 0x20000, 0x30000,\n"
    bundle("b.zip", {"bootloader.bin": bootloader, "partition_table.csv": table})
    out = run("-y", "--partition-table-offset", "0x8000", "write-bundle", "b.zip", ok=False)
    assert "but the bootloader records 0x12000, so it would not find the table there" in out


def test_the_public_api_takes_the_offset_by_name():
    from esp_idf_defs.partitions import PartitionTable
    from idftool import State
    from idftool.state import Loaded

    loaded = Loaded(None, PartitionTable(), None, None)
    assert loaded.partition_table_offset == PARTITION_TABLE_OFFSET
    state = State(port=None, baud=115200, no_reset=True, partition_table_file=None,
                  partition_table_offset=0x9000, partition_table_size=0xC00,
                  primary_bootloader_offset=0x0, recovery_bootloader_offset=None)
    assert state.partition_table_offset == 0x9000
    assert state.virtual_entries(PartitionTable())[0].offset == 0x9000
    state.partition_table_offset = None
    assert state.partition_table_offset == PARTITION_TABLE_OFFSET


# --- Where no bootloader records the partition table -----------------------------------------

#: A layout that leaves 0x8000 to 0x11000 free, so its table can sit anywhere up to 0x10000.
HIGH = "nvs, data, nvs, 0x11000, 0x6000,\nfactory, app, factory, 0x20000, 0x30000,\n"


def table_binary(csv, offset=0x8000):
    from idftool.partitions import parse_partition_table_csv
    return parse_partition_table_csv(csv, "test", offset, 0x0, None).to_binary()


def place_table(esp, offset, csv=HIGH):
    """`csv`'s table at `offset`, and none at 0x8000 unless that is `offset`."""
    esp.flash[0x8000:0x9000] = b"\xff" * 0x1000
    esp.flash[offset:offset + 0x1000] = table_binary(csv, offset).ljust(0x1000, b"\xff")


def test_the_table_is_found_where_no_bootloader_records_it(run, esp):
    place_table(esp, 0x10000)
    out = run("print-table")
    assert "factory" in out and "phy_init" not in out


def test_the_lowest_table_is_the_one_in_use(run, esp):
    esp.flash[0x10000:0x11000] = table_binary(HIGH, 0x10000).ljust(0x1000, b"\xff")
    assert "phy_init" in run("print-table")


def test_a_copy_of_a_table_inside_its_own_layout_is_not_taken_for_it(run, esp):
    copy = esp.region(0x8000, 0x1000)
    esp.flash[0x8000:0x9000] = b"\xff" * 0x1000
    esp.flash[0xa000:0xb000] = copy  # inside its own nvs, as an OTA table update stages one
    assert "No partition table in the first 128 KiB of the device" in run("print-table", ok=False)


def test_an_explicit_offset_on_erased_flash_says_so(run, esp):
    esp.flash[0x8000:0x9000] = b"\xff" * 0x1000
    assert "No partition table in the device at offset 0x8000: the flash there is erased" in \
        run("--partition-table-offset", "0x8000", "print-table", ok=False)


def test_a_table_written_to_a_blank_device_goes_at_0x8000(run, esp):
    esp.flash[0x8000:0x9000] = b"\xff" * 0x1000
    run("write-table", CHIP / "partition-table.bin")
    assert esp.region(0x8000, 2) == b"\xaa\x50"
    assert "phy_init" in run("print-table")


def test_an_image_without_a_table_says_so(run, tmp_path):
    image = bytearray((CHIP / "flash-image.bin").read_bytes())
    image[0x8000:0x9000] = b"\xff" * 0x1000
    (tmp_path / "blank.bin").write_bytes(bytes(image))
    assert "No partition table in the first 128 KiB of the image" in \
        run("print-image", "-f", tmp_path / "blank.bin", ok=False)


def test_the_table_is_looked_for_in_the_first_128_kib(run, esp):
    place_table(esp, 0x1F000, "factory, app, factory, 0x20000, 0x30000,\n")
    assert "factory" in run("print-table")


def test_a_table_past_the_first_128_kib_is_not_looked_for(run, esp):
    place_table(esp, 0x20000, "factory, app, factory, 0x30000, 0x30000,\n")
    assert "No partition table in the first 128 KiB of the device" in run("print-table", ok=False)


def test_a_bundle_moves_the_table_where_its_manifest_says(run, esp):
    place_table(esp, 0x8000)
    bundle("b.zip", {"partition_table.csv": HIGH, "manifest.json": {"partition_table_offset": "0x10000"}})
    out = run("write-bundle", "b.zip")
    assert "partition table: moved 0x8000 → 0x10000" in out  # though the layout matches
    assert esp.region(0x10000, 0x1000) == table_binary(HIGH, 0x10000).ljust(0x1000, b"\xff")
    assert "Erasing the old partition table at 0x8000" in out
    assert esp.region(0x8000, 0x1000) == b"\xff" * 0x1000
    assert "factory" in run("print-table")


def test_a_bundle_whose_table_is_where_its_manifest_says_writes_none(run, esp):
    place_table(esp, 0x10000)
    bundle("b.zip", {"partition_table.csv": HIGH, "manifest.json": {"partition_table_offset": 0x10000}})
    assert "Partition table already matches; not written" in run("write-bundle", "b.zip")


def test_a_bundle_that_requires_the_layout_refuses_to_move_the_table(run, esp):
    place_table(esp, 0x8000)
    bundle("b.zip", {"partition_table.csv": HIGH,
                     "manifest.json": {"partition_table_offset": "0x10000", "table": "require"}})
    out = run("write-bundle", "b.zip", ok=False)
    assert "This bundle puts the partition table at 0x10000, but this device's is at 0x8000" in out
    assert esp.region(0x10000, 2) == b"\xff\xff"


def test_a_bundle_whose_bootloader_moves_the_table_writes_it_even_where_it_matches(run, esp):
    bootloader = recording(bytes(esp.flash), 0x12000, 0x12000)[:0x8000]
    bundle("b.zip", {"bootloader.bin": bootloader,
                     "partition_table.csv": TABLE.replace("0x9000", "0x13000").replace("0xf000", "0x19000")
                                                 .replace("0x11000", "0x1b000")})
    place_table(esp, 0x8000, TABLE.replace("0x9000", "0x13000").replace("0xf000", "0x19000")
                .replace("0x11000", "0x1b000"))
    out = run("-y", "write-bundle", "b.zip", "--force")  # the patched description breaks its checksum
    assert "partition table: moved 0x8000 → 0x12000" in out
    assert esp.region(0x12000, 2) == b"\xaa\x50"


def test_a_bundle_whose_bootloader_moves_the_table_must_carry_one(run, esp):
    bootloader = recording(bytes(esp.flash), 0x12000, 0x12000)[:0x8000]
    bundle("b.zip", {"bootloader.bin": bootloader})
    out = run("write-bundle", "b.zip", "--force", ok=False)
    assert ("This bundle's bootloader reads the partition table at 0x12000, but this device's is at 0x8000, "
            "and the bundle carries no table to put there") in out


def test_a_manifest_offset_the_bundles_bootloader_does_not_record_is_refused(run, esp):
    bootloader = recording(bytes(esp.flash), 0x12000, 0x12000)[:0x8000]
    bundle("b.zip", {"bootloader.bin": bootloader, "partition_table.csv": HIGH.replace("0x11000", "0x13000"),
                     "manifest.json": {"partition_table_offset": "0x10000"}})
    out = run("write-bundle", "b.zip", ok=False)
    assert ("The bundle's manifest puts the partition table at 0x10000, but the bootloader records 0x12000"
            in out)


@pytest.mark.parametrize("value", ["0x10001", "sixteen", 0, True, []])
def test_a_table_offset_that_cannot_be_one_is_refused(run_offline, tmp_path, value):
    path = bundle(tmp_path / "b.zip", {"partition_table.csv": HIGH, "manifest.json": {"partition_table_offset": value}})
    assert '"partition_table_offset" must be a flash offset on a sector boundary' in \
        run_offline(f"print-bundle -f {path}", expect_error=True)


def test_print_bundle_says_where_the_table_goes(run_offline, tmp_path):
    path = bundle(tmp_path / "b.zip", {"partition_table.csv": HIGH, "manifest.json": {"partition_table_offset": "0x10000"}})
    assert "Partition table: partition_table.csv at 0x10000" in run_offline(f"print-bundle -f {path}")


def test_an_image_is_read_where_its_table_is(run, tmp_path):
    image = bytearray((CHIP / "flash-image.bin").read_bytes())
    image[0x8000:0x9000] = b"\xff" * 0x1000
    image[0x10000:0x11000] = table_binary(HIGH, 0x10000).ljust(0x1000, b"\xff")
    (tmp_path / "moved.bin").write_bytes(bytes(image))
    out = run("print-image", "-f", tmp_path / "moved.bin")
    assert "factory" in out and "phy_init" not in out


def test_a_caller_with_its_own_connection_finds_the_table_once(esp):
    """partition_table_offset is for a tool that drives its own ESPLoader, such as esp-dut."""
    from idftool import partition_table_offset

    place_table(esp, 0x10000)
    assert partition_table_offset(esp) == 0x10000
    reads = len(esp.reads)
    assert partition_table_offset(esp) == 0x10000
    assert len(esp.reads) == reads


def test_the_table_is_looked_for_again_once_idftool_writes_where_it_looks(esp):
    from idftool import partition_table_offset
    from idftool.flash import write_flash

    place_table(esp, 0x10000)
    assert partition_table_offset(esp) == 0x10000
    write_flash(esp=esp, addr_data=[(0x8000, table_binary(HIGH, 0x8000))])
    assert partition_table_offset(esp) == 0x8000
