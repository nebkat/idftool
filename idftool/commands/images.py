"""Whole-flash images: ``create-image``, ``dump-image``, ``write-image``, ``print-image``."""
import os.path
import time
from typing import Any, Iterable, Optional

import rich_click as click

from esptool import ESPLoader
from esptool.cmds import read_flash, merge_bin

from esp_idf_defs import ImageMetadata, ChipId
from esp_idf_defs.partitions import APP_TYPE, PartitionDefinition, PartitionTable

from idftool.apps import find_bootloader, identify_image, print_partition_table_and_apps
from idftool.cli import cli, pass_state
from idftool.display import say
from idftool.flash import flash_options, option_group, write_flash, write_flash_options
from idftool.params import BASED_INT, INPUT_FILE, fetch_pairs
from idftool.partitions import check_image_file, get_partition_address, image_reader, is_erased, \
    require_partitions
from idftool.secure_boot import check_signed
from idftool.state import State

# The erase is the option that needs finding, so keep it out of the pass-through panel.
option_group('write-image', '--erase')

def create_image(state: State, output_file: str, output_format: str, flash_partition_table: bool,
                 files: Iterable[str]) -> None:
    loaded = state.setup(needs_device=False)
    files = list(files)
    if len(files) % 2 != 0:
        raise ValueError("Files list must contain pairs of partition name and input file")

    addr_data: list[tuple[int, str | bytes]] = []
    for partition_name, input_file in list(zip(files[::2], files[1::2])):
        partition, address = get_partition_address(
            loaded.partition_table, loaded.partition_table_entry, loaded.bootloader_entry, partition_name)
        input_file_size = os.path.getsize(input_file)
        if input_file_size > partition.size:
            raise ValueError(
                f"Input file {input_file} size {input_file_size:#x} exceeds partition {partition.name} size {partition.size:#x}")
        addr_data.append((address, input_file))
        print(f"Merging file {input_file} (size={input_file_size:#x}) to partition {partition.name} (offset={address:#x}, size={partition.size:#x})")

    # Add partition table if requested
    if flash_partition_table:
        partition_table_binary = loaded.partition_table.to_binary()
        addr_data.append((loaded.partition_table_entry.offset, partition_table_binary))

    merge_bin(
        addr_data=addr_data,
        flash_freq="keep",
        flash_mode="keep",
        flash_size="keep",
        chip='esp32', # Does not matter since we are keeping all flash parameters
        output=output_file,
        output_format=output_format,
        partition_table=loaded.partition_table
    )


@cli.command('create-image', help='Merge partition binaries into a single flash image')
@click.option('-o', '--output', 'output_file', required=True, help='Output filename')
@click.option('-f', '--format', 'output_format', type=click.Choice(['raw', 'uf2', 'hex']),
              default='raw', show_default=True, help='Output format')
@click.option('--flash-partition-table', is_flag=True, help='Include the partition table in the image')
@click.argument('files', nargs=-1, required=True, callback=fetch_pairs, metavar='PARTITION FILENAME ...')
@pass_state
def cmd_create_image(state: State, output_file: str, output_format: str,
                     flash_partition_table: bool, files: tuple[str, ...]) -> None:
    return create_image(state, output_file, output_format, flash_partition_table, files)


def dump_image(state: State, output_file: Optional[str], size: Optional[int] = None) -> None:
    """Dump flash to an image file, the whole chip unless `size` bounds it.

    A large flash is mostly empty — everything past the last partition is erased — and it all
    has to come back over one serial read, which is slow and gives a long transfer more chance
    to time out. `size` reads only the first N bytes, which is usually all that is worth having.
    """
    esp = state.connect()
    flash_size, source = state.device_flash_size()
    if size is None:
        if flash_size is None:
            raise click.UsageError(f"The flash size is unknown ({source}): pass --size, or "
                                   f"--flash-size (e.g. --flash-size 16MB)")
        size = flash_size
    elif flash_size is not None and size > flash_size:
        raise click.UsageError(f"--size {size:#x} is larger than the flash "
                               f"({flash_size:#x}, {source})")

    if not output_file:
        chip = esp.CHIP_NAME.lower().replace(' ', '-')
        try:
            mac = esp.read_mac("BASE_MAC")
            serial = ''.join(f"{b:02x}" for b in mac)
        except Exception:
            serial = "unknown"
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        output_file = f"{chip}-{serial}-{timestamp}.img"

    print(f"Dumping {size:#x} bytes of flash to {output_file}...")
    read_flash(esp, address=0, size=size, output=output_file)


@cli.command('dump-image', help='Dump the flash to an image file')
@click.argument('output_file', required=False)
@click.option('--size', type=BASED_INT, default=None,
              help='Bytes to read from the start of flash  [default: the whole chip]')
@pass_state
def cmd_dump_image(state: State, output_file: Optional[str], size: Optional[int]) -> None:
    return dump_image(state, output_file, size)


def image_regions(image_data: bytes, base: int, partitions: Iterable[Optional[PartitionDefinition]],
                  sector_size: int) -> list[tuple[int, bytes]]:
    """`image_data`, which starts at flash offset `base`, cut at each partition's start and end.

    esptool compares and diffs each region on its own. A cut that falls inside a sector is
    left out: esptool writes whole sectors, so a region has to start on one.
    """
    end = base + len(image_data)
    cuts = {base, end}
    for partition in partitions:
        if partition is None:
            continue
        for at in (partition.offset, partition.offset + partition.size):
            if base < at < end and at % sector_size == 0:
                cuts.add(at)
    points = sorted(cuts)
    return [(start, image_data[start - base:stop - base]) for start, stop in zip(points, points[1:])]


def write_image(state: State, image_file: str, erase: bool = True, **options: Any) -> None:
    """Write a whole-flash image, **erasing the entire flash first** unless `erase` is False.

    The erase is a full chip erase, not just the span the image covers: everything past the
    end of the image file goes too. It is on by default because that is what writing a
    whole-flash image has always meant here, and it is what makes a reflash reproducible —
    but a full image whose partition table matches the device overwrites everything it cares
    about anyway, so it is usually unnecessary.

    It is also mutually exclusive with `skip_flashed`: nothing can already match on a chip
    that was just wiped, so asking for both is an error rather than a silent no-op.

    The image is written as one region per partition it covers (see :func:`image_regions`),
    so with `erase` off, `skip_flashed` leaves every region the device already holds
    unwritten, and `diff` writes only the sectors of the others that differ. A data partition
    the image leaves blank and the device has written to differs, and is blanked again: the
    flash ends up as writing the whole image would leave it.

    Any other keyword argument is forwarded to esptool's ``write_flash`` (see
    :data:`idftool.flash.WRITE_FLASH_OPTIONS`).
    """
    if 'erase_all' in options:
        raise click.UsageError("write-image spells esptool's erase_all as `erase` "
                               "(--erase/--no-erase)")
    if erase and options.get('skip_flashed'):
        raise click.UsageError(
            "skip_flashed does nothing when the flash is erased first — nothing can match a "
            "chip that was just wiped. Pass --no-erase (erase=False) to write only the "
            "regions that differ.")

    loaded = state.setup(image_file=image_file, writing=True, force=bool(options.get('force')))
    esp = loaded.esp
    bootloader_entry = loaded.bootloader_entry
    # setup() connects, and the connection gives the bootloader offset.
    assert esp is not None and bootloader_entry is not None
    if os.path.getsize(image_file) == 0:
        raise RuntimeError(f"Image file '{image_file}' is empty")
    with open(image_file, 'rb') as f:
        f.seek(bootloader_entry.offset)
        bootloader_binary = f.read(bootloader_entry.size)
    try:
        bootloader_image_metadata = ImageMetadata.from_bytes(bootloader_binary)
    except (RuntimeError, ValueError) as e:
        raise RuntimeError("Invalid bootloader in image, check the input file (chip type may be incorrect)")\
            from e

    if bootloader_image_metadata.header.chip_id.value != esp.IMAGE_CHIP_ID:
        raise RuntimeError(
            f"Chip ID mismatch: "
            f"attempting to flash {bootloader_image_metadata.header.chip_id.name} image "
            f"to {ChipId(esp.IMAGE_CHIP_ID).name} device"
        )

    with open(image_file, 'rb') as image_f:
        read = image_reader(image_f, os.path.getsize(image_file))
        images = [("The image's bootloader", bootloader_binary)] + [
            (f"The image's app in '{p.name}'", data)
            for p in loaded.partition_table if p.type == APP_TYPE
            for data in [read(p.offset, p.size)] if identify_image(data) is not None
        ]
        image_f.seek(esp.BOOTLOADER_FLASH_OFFSET)
        image_data = image_f.read()
    _check_signed(esp, images, options.get('force', False))

    say(f"Writing image '{image_file}'...")
    write_flash(
        esp=esp,
        addr_data=image_regions(image_data, esp.BOOTLOADER_FLASH_OFFSET,
                                [*loaded.partition_table, loaded.partition_table_entry,
                                 bootloader_entry],
                                esp.FLASH_SECTOR_SIZE),
        flash_size='detect',
        **write_flash_options(options, erase_all=erase),
    )


def _check_signed(esp: ESPLoader, images: list[tuple[str, bytes]], force: bool) -> None:
    """:func:`check_signed`, or with `force` a warning."""
    try:
        check_signed(esp, images)
    except RuntimeError as e:
        if not force:
            raise RuntimeError(f"{e}. Pass --force to write it anyway.") from None
        print(f"Warning: {e} (writing it anyway, --force)")


@cli.command('write-image', aliases=['reflash'],
             short_help='Write a full flash image to the device')
@click.argument('image_file', type=INPUT_FILE)
@click.option('--erase/--no-erase', default=True, show_default=True,
              help='Erase the entire flash before writing')
@flash_options
@pass_state
def cmd_write_image(state: State, /, image_file: str, erase: bool, **options: Any) -> None:
    """Write a full flash image to the device.

    The whole flash is erased first, including whatever lies past the end of the image —
    pass --no-erase to write only what the image contains. --no-erase is also what
    --skip-flashed needs: nothing can already match a chip that was just wiped, so the two
    together are refused rather than quietly doing nothing.
    """
    return write_image(state, image_file, erase, **options)


def print_image(state: State, image_file: str) -> None:
    image_size = os.path.getsize(image_file)
    with open(image_file, 'rb') as f:
        read = image_reader(f, image_size)
        table_offset = state.read_table_offset(read, image_size)
        check_image_file(image_file, table_offset)
        partition_table_binary = read(table_offset, state.partition_table_size)
        if is_erased(partition_table_binary):
            raise RuntimeError(f"No partition table in the image at offset {table_offset:#x}: the flash there is erased")
        try:
            partition_table = PartitionTable.from_binary(partition_table_binary)
        except (RuntimeError, ValueError) as e:
            raise RuntimeError(f"Could not parse partition table at offset {table_offset:#x}") from e
        require_partitions(partition_table, f"image at offset {table_offset:#x}")

        print(f"Image: {image_file} ({image_size:#x} bytes)")
        print()
        print_partition_table_and_apps(
            partition_table, read, find_bootloader(read, table_offset))


@cli.command('print-image', help='Print partition table and app info from a flash image file')
@click.option('-f', '--file', 'image_file', type=INPUT_FILE, required=True, help='Flash image file to read')
@pass_state
def cmd_print_image(state: State, image_file: str) -> None:
    return print_image(state, image_file)
