# Changelog

All notable changes to this project are documented here. The format is
based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- The partition table is read where the bootloader records it: the
  `partition_table_offset` field esp-idf#19102 proposes for
  `esp_bootloader_desc_t`. Device commands take it from the device's
  bootloader, `print-image` and `write-image` from the image's, and
  `write-bundle` from the bundle's `bootloader.bin` when it carries one.
  Bootloaders without the field leave it 0, and the table is then found as
  before. A table placed somewhere else than the bootloader records, by
  `--partition-table-offset`, the bundle's `partition_table_offset` or the
  table's own `partition_table` row, is refused by `write-table`, `write-image`
  and `write-bundle` unless `--force`, and read from there with a warning by
  everything else.

### Changed
- `setup`'s `writing` and `force` are new keyword arguments.

### Fixed
- `write-bundle` writes the table where the bundle's `bootloader.bin` moves it
  even where its layout matches the device's, so a device isn't left with no
  table where its new bootloader looks, and refuses a bundle whose bootloader
  moves the table without carrying one (#25).

## [v1.11.0] — 2026-12-12

### Added
- On a device with a Secure Boot v2 key digest burned, a bootloader or app no
  trusted key signs is refused by every write that puts one on it, a
  whole-flash image's included, as is every one in secure download mode, where
  the eFuses can't be read; `--force` writes it anyway.
  `idftool.secure_boot.signers(image)` and `trusted_digests(esp)` give the keys
  that sign an image and the digests a device trusts.

## [v1.10.0] — 2026-12-11

### Added
- The partition table is the first one in the first 128 KiB of flash, so a
  device or flash image built with a moved table
  (`CONFIG_PARTITION_TABLE_OFFSET`) is read without `--partition-table-offset`.
  A copy of a table kept inside its own layout isn't taken for it, and with no
  table found idftool says so rather than reporting 0x8000 erased. A table
  placed on a chip without one, or laid out with no device, goes at 0x8000.
- `idftool.partition_table_offset(esp)` says where the partition table is on
  the chip an `ESPLoader` is connected to, by the same rule, for a tool that
  drives its own connection.
- A bundle's manifest says where its table goes with `partition_table_offset`.
  `create-bundle --from-build` writes the build's for a reflash bundle, and
  `print-bundle` shows where the table goes. `write-bundle` writes a table that
  moves even where its layout matches the device's, and erases the old one so
  it isn't found first; `table: require` refuses the move.

### Changed
- A bundle manifest's `tableMatch` is `partition_table_match`. `tableMatch` is
  no longer read.
- Erased flash at `--partition-table-offset` is reported as "No partition table
  in … at offset 0x…: the flash there is erased", not as an empty table.
- `State.partition_table_offset` is the offset in use, found as above unless
  set; `State.explicit_partition_table_offset` is `--partition-table-offset`,
  or None. `Loaded.partition_table_offset` and `virtual_entries`'
  `partition_table_offset` are new keyword arguments.

## [v1.10.0-beta.1] — 2026-11-27

### Added
- The partition table is read where the bootloader records it: the
  `partition_table_offset` field esp-idf#19102 proposes for
  `esp_bootloader_desc_t`. Device commands take it from the device's
  bootloader, `print-image` and `write-image` from the image's, and
  `write-bundle` from the bundle's `bootloader.bin` when it carries one.
  Bootloaders without the field leave it 0, and the table is then at 0x8000
  as before. A table placed somewhere else than the bootloader records, by
  `--partition-table-offset` or the table's own `partition_table` row, is
  refused by `write-table`, `write-image` and `write-bundle` unless `--force`,
  and read from there with a warning by everything else.
- `idftool.partition_table_offset(esp)` says where the partition table is on
  the chip an `ESPLoader` is connected to, by the same rule, for a tool that
  drives its own connection (esp-dut reads the table there).

### Changed
- Erased flash where the partition table should be is reported as "No partition
  table in … at offset 0x…: the flash there is erased", not as an empty table.
- `State.partition_table_offset` is the offset in use, found as above unless
  set; `State.explicit_partition_table_offset` is `--partition-table-offset`,
  or None. `Loaded.partition_table_offset`, `virtual_entries`'
  `partition_table_offset` and `setup`'s `writing` and `force` are new keyword
  arguments.

## [v1.9.1] — 2026-12-01

### Added
- `create-bundle --from-build <build dir>` makes a bundle from an ESP-IDF build's
  `flasher_args.json`. `--kind reflash` (the default) does what the build's merged
  image does, as partition operations: the table, the bootloader, the app as
  `@factory.bin`, every other image by the partition it starts, and an erase of
  each data partition the merged image would blank. `--kind factory` is the app
  alone. The manifest is named after the project, version and kind, describes
  what flashing it does, and carries the build's chip.
- `create-bundle --name` and `--description` set any bundle's name and
  description in its manifest, adding one if there is none and replacing what
  `--manifest` gives.
- `--flash-size` gives the device's flash size when it can't be found, for the
  partition table checks and `dump-image`.

### Fixed
- A flash size esptool can't detect no longer crashes every command that reads
  the device's partition table. The size now comes from the bootloader's image
  header when the flash chip isn't recognised. Reading a table that doesn't fit
  in flash only warns; `write-table` and `write-bundle` still refuse, and also
  refuse when the size can't be found at all, until `--flash-size` or `--force`
  is given. `dump-image` asks for `--size` instead of crashing.

## [v1.9.0] — 2026-11-27

### Added
- `select_device` takes `default`, the port the cursor starts on when it is
  listed; `list_ports`, asked again on each refresh for the ports offered;
  `allow_back`, which adds a Back row and the left key, returning None; and
  `allow_quit`, which leaves out the Quit row and `q` when false, for a caller
  with a menu to return to.
- A local port named with `--port` that another process holds is reported
  before connecting ("Warning: /dev/… is held by idf.py (pid …)"), and at a
  terminal there's an offer to kill the holder, as `k` does in the port list.
  `--kill-holders` kills it without asking, for scripts.
- `--only-device` uses the one ESP or USB-serial adapter port connected, and
  fails if there are none or several.
- Files to read can be given as an `http://` or `https://` URL, e.g.
  `idftool factory https://example.org/app.bin`.

### Changed
- No device is picked without asking any more. Without a terminal, or with
  `-y`, a command that needs a device fails unless `-p`, `-m`, `--usb-serial`
  or `--only-device` gives one. Before, esptool tried each port, resetting it,
  and the first ESP to answer was used; `monitor`, `idf.py` and the esptool
  passthroughs picked a port themselves.
- A differential write's summary reads "320 kB written (2 regions) · 704 kB
  unchanged · 1.8 s, 1459 kbit/s", or "already in flash · 1.00 MB unchanged".
  Data with no file name is no longer called "Input bytes": "Comparing against
  flash at 0x…".

### Fixed
- A differential write's progress moves while it writes. It is drawn as a map
  of the region: unchanged, to write, written and not compared yet, each in its
  own colour, with the figures under it. Before, the bar stood still while each
  run of changed sectors was written
  ([#26](https://github.com/nebkat/idftool/issues/26)). Without a terminal,
  only the summary is printed.
- Output piped or redirected on Windows is written as UTF-8. Before, `view`
  of erased flash and messages with `→` or `—` failed with
  `UnicodeEncodeError` ([#14](https://github.com/nebkat/idftool/issues/14)).

## [v1.8.0] — 2026-11-13

### Added
- idftool ships a `py.typed` marker: the library is annotated and passes
  `mypy --strict`, so a strict project type-checks its calls into idftool
  without `follow_untyped_imports`. `from idftool import State, write_image`
  and the other re-exports carry their real types.

### Changed
- Requires esp-idf-defs 0.1.8, its first typed release.

### Fixed
- `get-boot`, `ota` and the partition table's active marker count only `ota_0`
  to `ota_15` as OTA slots; a `test` app partition made them pick the wrong
  slot once the OTA sequence passed the number of real slots.
- `app-info`, `print-image` and `print-bundle` show an app's real maximum chip
  revision (esp-idf-defs 0.1.8 reads it from the right header offset).

## [v1.7.0] — 2026-11-05

### Added
- `idftool.ports.esp_ports()` lists the ports an ESP board may be on: those on a
  USB-serial adapter from `ESP_ADAPTER_VIDS`, the vendors the picker names, or
  every port when none is.

## [v1.6.3] — 2026-10-29

### Fixed
- `enter-bootloader -p` finds a Windows COM port or an `rfc2217://` port, rather
  than waiting forever for a path that never appears.

## [v1.6.2] — 2026-10-29

### Changed
- A `State` from `State.attached` is quiet: it prints no tables along the way,
  and the write commands narrate through esptool's logger, so a caller's own
  logger (`log.set_logger`) receives idftool's lines and nothing reaches
  stdout. `State(quiet=True)` does the same for a `State` of its own.

## [v1.6.1] — 2026-10-29

### Changed
- `write-image` writes an image one partition at a time, using the image's own
  table. With `--no-erase`, `--skip-flashed` leaves out each partition the
  device already holds and `--diff` rewrites only the changed sectors of the
  rest, instead of skipping only when the whole image matched.

## [v1.6.0] — 2026-10-29

### Added
- `State.attached(esp)` drives a connection the caller already holds, for
  calling commands as functions: the port, baud and bootloader offset come
  from the connection, and the chip is never reset.

## [v1.5.0] — 2026-10-24

### Added
- Works over `rfc2217://` ports, such as a board shared through
  esp-rfc2217-relay: the sync timeout allows for a network round trip, and
  port settings are sent only when they change, not around every command.

## [v1.4.0] — 2026-10-22

### Changed
- Requires esptool 5.6. Its espefuse carries its own bitstring, so neither
  idftool nor its frozen builds depend on the bitstring package.

## [v1.3.1] — 2026-10-07

### Changed
- A process holding a port is named by what it runs (`esp-rfc2217-relay`,
  `bench`, `idf_monitor`), not as `Python`.

## [v1.3.0] — 2026-10-02

### Added
- `set-nvs --csv` sets every key in a CSV without touching the rest of the
  partition. Bundle `set-nvs` ops take a CSV as `file`.

### Changed
- The progress bar for sector-by-sector writes matches esptool's: sizes in
  kB/MB and elapsed time.

## [v1.2.0] — 2026-10-01

### Added
- `IDFTOOL_PROBE=1` probes by default; `--no-probe` skips it.
- `dump-bundle` includes the bootloader.
- `write` and `write-bundle` check that apps and bootloaders are the right kind
  of image for the chip. `--force` writes them anyway.
- `print-image`, `print-bundle` and `app-info` show which chip the bootloader
  is for.
- Bundles take `@factory.bin` and `@ota.bin`, which flash like `factory` and
  `ota`.
- Bundles take an optional `manifest.json`: a name, the target chip, and ops
  that set NVS keys, edit files, erase partitions and set the boot slot.
- `--hmac-key` reads and writes NVS encrypted with the HMAC key protection
  scheme.
- `write-bundle` checks every partition name before writing, and writes the
  partition table only if it differs. A manifest can ask first, or refuse a
  device whose layout differs.

### Changed
- Partition names can't start with `@`.
- Every write skips what's already in flash and rewrites only the sectors that
  changed, not just `ota` and `factory`. `write-image` is unchanged.

## [v1.1.0] — 2026-09-30

### Added
- `idf.py`, `esptool` and `espefuse` run Espressif's tools on the selected device.
- Plugins define how devices are named, from custom probing (e.g. eFuse, NVS).

### Changed
- `monitor` and `idf.py` use `-b` when it's given.

## [v1.0.0] — 2026-09-29

### Added
- [Documentation site](https://nebkat.github.io/idftool/).
- `monitor` runs `esp-idf-monitor` on the selected device.
- `-m`/`--mac` selects a device by MAC address, `--usb-serial` by USB serial
  number.
- `ota` and `factory` skip writes already in flash, and rewrite only the
  sectors that changed. `--skip-flashed` and `--diff` do the same for the
  other write commands.
- `devices --probe` adds each port's chip and MAC. `ports` is an alias.

### Changed
- The device picker no longer resets boards to list them. `p` identifies the
  highlighted port's chip; `--probe` identifies every port.
- `devices` shows the adapter type, USB serial number and location.
- Tables are boxed and coloured on a terminal, and plain Markdown when piped.
- After picking a device, the re-run hint also offers the `-m` or
  `--usb-serial` form.
- Requires `esptool` 5.4 or later. Supports `esp-idf-nvs-partition-gen` 0.3.

### Fixed
- `write-bundle` accepts a bundle with an empty OTA slot, as `dump-bundle` saves
  one.
- `make install` no longer breaks an `idftool` that's already running.

## [v0.10.0] — 2026-09-10

### Added
- `app-info` (alias `print-app`) prints the app description of a bare
  application binary.
- Without `-p`, `idftool` asks which device to use. `-y` skips the prompt.
- `k` in the device picker kills a process holding the port (macOS/Linux).
- `idftool.ports.select_device()`, with an `identify` hook.

## [v0.9.0] — 2026-08-27

### Changed
- **Breaking.** `get_port_list` is no longer importable from `idftool.ports`.
  Serial port discovery now comes from `esp-pylib`, which publishes both shapes
  directly:

  ```python
  from esp_pylib.serial_ports import get_port_names  # ["/dev/ttyUSB0", ...]
  from esp_pylib.serial_ports import get_port_list   # ListPortInfo objects
  ```

  `idftool.ports.get_port_list` returned names, so `get_port_names` is the
  drop-in replacement. It was removed instead of quietly re-pointed because
  esp-pylib's `get_port_list` returns objects, not names — had the old name been
  kept, code would have carried on importing it and failed somewhere further
  along, holding a `ListPortInfo` where it expected a string. `prompt_for_port`
  is unchanged.

- The likely Espressif device is now offered first wherever ports are listed or
  guessed: `devices` prints it at the top, the picker highlights it, and
  connecting without `-p` tries it before anything else. It used to be sorted to
  the bottom and tried last, so a machine with other serial devices attached
  would work through those first.

- Port discovery — which devices are hidden, how they are ranked, and the
  vid/pid/name/serial filters — is now whatever esp-pylib does, shared with
  `esptool`, rather than a copy maintained here.

### Added
- `esp-pylib` is now a dependency (`>=1.1.4,<2`).

## [v0.8.1] — 2026-08-27

### Fixed
- Dependency pins no longer fight the ESP-IDF Python environment. `idftool` is
  installed into that env, which pins `esptool` and `esp-idf-nvs-partition-gen`
  itself — IDF 6.0 and 6.1 both ship `esptool` 5.3.1 and nvs-partition-gen 0.1.9,
  so the compatible-release pins (`~=5.2.0`, `~=0.2.0`) were reported as
  conflicts on every pip operation there, and IDF wins the tie. Both are now
  ranges wide enough to hold whatever IDF installs (`esptool>=5.2,<6`,
  `esp-idf-nvs-partition-gen>=0.1.9,<0.3`); the API `idftool` actually uses is
  present across them. nvs-partition-gen 0.1.9 and 0.2.0 differ only by an error
  message, and the ceiling stops short of 0.3.0, which replaces the argparse
  entry point `generate(args)` is reached through.

## [v0.8.0] — 2026-08-21

### Changed
- **Breaking.** Commands that can read either a partition or a file now take
  the partition as their first positional argument and the file behind
  `-f`/`--file`, matching `read`/`write`/`erase`/`view`. Commands whose subject
  can only be a file take `-f` as well, so there is no per-command exception to
  remember. Files that are *payloads* (`write-table`, `factory`, `ota`) or
  outputs (`-o`) are unaffected.

  | Was | Now |
  |-----|-----|
  | `print-fs image.bin` | `print-fs -f image.bin` |
  | `print-fs --partition storage` | `print-fs storage` |
  | `extract-fs image.bin DEST` | `extract-fs -f image.bin DEST` |
  | `print-image flash.bin` | `print-image -f flash.bin` |
  | `print-bundle release.zip` | `print-bundle -f release.zip` |
  | `print-table partitions.csv` | `print-table -f partitions.csv` |
  | `print-nvs`/`get-nvs`/`set-nvs` | `PARTITION`, or `-f FILE` |

  Passing a file where a partition now belongs is caught before connecting, so
  it fails with a usage error naming the `-f` form rather than a serial
  timeout.
- **Breaking.** `convert-table` is now `create-table`, matching the `create-X`
  builder in every other family (`create-image`, `create-bundle`, `create-nvs`,
  `create-fs`). `convert-table` remains as a command alias; the library function
  is `idftool.create_table`. Its `--format` option lost its `-f` short form,
  which now means `--file` everywhere else.

### Added
- NVS partitions can now be read and edited, not just generated. ESP-IDF's
  `nvs_partition_gen` can only build an image from scratch, so `idftool` has its
  own NVS parser and entry encoder in `idftool.nvs`; the encoder is pinned to
  the generator's output byte for byte by the test suite, blob chunking
  included.
  - `print-nvs` (alias `list-nvs`) lists the key/value pairs in a partition on
    the device, or in an image file with `-f`. `--pages` also shows the page map.
  - `extract-nvs -f image.bin out.csv` dumps the contents back to an
    `nvs_partition_gen` CSV, which feeds straight back into `create-nvs`;
    `read-nvs PARTITION out.csv` does the same from the device.
  - `get-nvs` prints the value of one or more keys, bare and one per line, for
    use in scripts. `--raw` writes a blob's bytes to stdout.
  - `set-nvs` sets or deletes keys in a partition or image that already exists.
    The type of
    an existing key is taken from the entry being replaced, so only a new key
    needs one spelled out. Changes are appended the way the firmware writes
    them — the replaced entry is marked erased rather than overwritten — so the
    rest of the partition is untouched and a device write only re-flashes the
    4 KiB pages that changed. With no room left to append, the image is
    compacted instead, which `--rewrite` also asks for directly.

  Encrypted NVS partitions are not supported yet.
- Every command that writes to flash — `write`, `write-image`, `write-nvs`,
  `write-fs`, `write-bundle`, `factory`, `ota`, `set-nvs` — now passes `esptool`'s
  `write_flash` options through, as flags (`--skip-flashed`,
  `--compress`/`--no-compress`, `--encrypt`, `--force`,
  `--ignore-flash-enc-efuse`, `--no-progress`) and as keyword arguments on the
  matching library function, which also reach the ones that take images rather
  than a yes/no (`diff_with`, `no_diff_verify`, `encrypt_files`, `erase_all`).

  `--skip-flashed` is the interesting one: `esptool` compares the MD5 of what is
  already in flash against the data about to be written and skips the writes
  that would change nothing, so re-flashing an up-to-date partition costs a
  checksum instead of a write. The check is per file, not per sector, so it is
  all-or-nothing for each one.

  An option `esptool` does not know is rejected rather than ignored. It reads its
  keyword arguments with `kwargs.get`, so a misspelled one would otherwise be a
  write that quietly did something else.
- `dump-image` learned `--size`, which reads only the first N bytes instead of the
  whole chip. Most of a large flash is erased — everything past the last
  partition — and pulling it all back as one serial read is slow and gives a
  long transfer more chance to time out.
- `write-image` learned `--no-erase`, which writes only what the image contains
  instead of erasing the whole chip first. The erase stays on by default —
  that is what writing a whole-flash image has always meant here — but it is
  mutually exclusive with `--skip-flashed`, since nothing can already match a
  chip that was just wiped. Asking for both is an error rather than a silent
  no-op.

### Fixed
- The `rich-click` requirement is now `>=1.9`, which is the version that
  actually added native command aliases. The declared `>=1.8` floor allowed
  1.8.9 to be installed, where the `aliases=` kwarg on a command raises
  `TypeError: Command.__init__() got an unexpected keyword argument 'aliases'`
  at import time, so every `idftool` invocation failed.

## [v0.7.0] — 2026-08-18

### Added
- Filesystem partitions can now be built, flashed, listed, and extracted, for
  all three filesystems ESP-IDF mounts from a data partition — FAT, littlefs,
  and SPIFFS:
  - `create-fs` builds an image from a directory, offline. Size and filesystem
    come from `--size`/`--type`, or from `--partition` and its subtype.
  - `write-fs` builds an image and flashes it to a named partition. A prebuilt
    image is passed through instead of rebuilt, the way `write-nvs` handles a
    prebuilt NVS binary.
  - `read-fs` reads a partition off the device and extracts it to a directory;
    `extract-fs` does the same for a local image file.
  - `print-fs` (alias `list-fs`) lists the contents of an image file or of a
    partition on the device.

  The filesystem is taken from `--type` if given, else from the partition's
  subtype (`fat`, `littlefs`, `spiffs`), else detected from the image, so most
  invocations need neither. Per-filesystem options (`--fat-sector-size`,
  `--littlefs-name-max`, `--spiffs-page-size`, …) default to ESP-IDF's own
  Kconfig defaults and only need setting when the device's sdkconfig differs.
- FAT images are wrapped in ESP-IDF's wear levelling container by default —
  how `esp_vfs_fat_spiflash_mount_rw_wl` expects a `fat` partition in SPI flash
  to look — and unwrapped transparently when read back, including images the
  device has since written to, where the filesystem has been shifted and
  rotated by the wear levelling layer. `--no-fat-wear-levelling` produces a
  bare image.
- New dependencies: `pyfatfs` (used through its low-level `PyFat` API, so its
  PyFilesystem2 dependency is never imported) and `littlefs-python` (the same
  library `esp_littlefs` generates images with). SPIFFS needs no dependency:
  ESP-IDF's `spiffsgen` is vendored, and `idftool` adds the reader ESP-IDF does
  not ship. The backends are imported lazily, so no other command pays for
  them at startup.

### Changed
- The command layer is split out of `idftool/__main__.py`, which had grown to
  ~1,500 lines holding all 25 commands plus every shared helper. Commands now
  live one family per module under `idftool/commands/`, with the pieces they
  share in `idftool/cli.py` (the command group and global options),
  `idftool/state.py` (`State`/`Loaded`), `idftool/partitions.py`,
  `idftool/apps.py`, `idftool/nvs.py`, `idftool/ports.py`, and
  `idftool/params.py`. `__main__.py` is now just the entry point.

  No behaviour change: every command's `--help` output is byte-identical, and
  the library API (`from idftool import State, write_image, …`) is unchanged —
  it now resolves each name from the module that defines it. Code reaching into
  `idftool.__main__` for internals (e.g. `idftool.__main__.State`) must import
  from the defining module instead.

## [v0.6.1] — 2026-08-10

### Fixed
- A flash read that fails while printing the partition table no longer aborts
  the command before it starts. The otadata read (used only to mark the active
  app partition) now reports a warning and carries on, and unreadable app
  slots render as `<READ ERROR>` in the table instead of raising `esptool`'s
  `FatalError` out of the printer — requires `esp-idf-defs` v0.1.5.

## [v0.6.0] — 2026-08-02

### Added
- `idftool` is now importable as a library, esptool-style: every command's
  logic is exposed as a plain function (`write_image`, `factory`, `ota`,
  `read_partition`, `write_partitions`, `dump_bundle`, …) that takes a
  `State` — which owns the serial connection — plus the same arguments as
  the CLI command. `from idftool import State, write_image, factory, ota`
  works with no import side effects, letting callers drive several
  operations over a single connection. The CLI is unchanged: each command
  is now a thin wrapper around its function.
- `enter-bootloader` with no `-p/--port` now shows an interactive picker of
  the visible serial ports (best-guess Espressif device first) with a
  "type manually" escape hatch, since the target may not have appeared yet.
  Falls back to the usual usage error when stdin isn't a TTY.

### Fixed
- `write-bundle` no longer crashes with an internal `StopIteration` when
  flashing a bundle that includes the partition table; it now uses the
  resolved partition-table offset directly.
- `print-table`/`list` moved from the Discovery help panel into the
  Partition table panel.

## [v0.5.1] — 2026-07-18

### Fixed
- Addressing a partition by a numeric offset that matches no partition now
  reports a clear error instead of crashing with an internal `StopIteration`
  (affects `read`, `write`, `erase`, `view`, `create-image`, `create-bundle`,
  and `create-nvs`/`write-nvs`).

## [v0.5.0] — 2026-07-17

### Changed
- The CLI is rebuilt on [click](https://click.palletsprojects.com/) and
  [rich-click](https://github.com/ewels/rich-click) (like `esptool`): `--help`,
  usage, and errors now render in boxed panels, and commands are grouped into
  labelled sections. Command names, arguments, options, aliases (`reflash`,
  `list`), and behaviour are unchanged — only the help/usage and error
  formatting differ.

### Added
- `create-table` as an alias for `convert-table`.
- `create-nvs` and `write-nvs` now accept a pre-built NVS binary image as
  input (auto-detected), not only a CSV — it is validated against the
  partition size and padded to it, instead of failing when parsed as CSV.
- A test suite: an offline suite (no hardware) plus a real-device suite that
  cycles every command against a connected ESP, with fixtures built from a
  small ESP-IDF app (`make test-offline` / `make test-device`).

### Fixed
- `write-bundle` now reports a clear error when a bundle entry is larger than
  its target partition, instead of crashing with an `AttributeError`.

## [v0.3.0] — 2026-07-15

### Added
- Partition table file commands that make the table itself the subject
  (a positional file), keeping the global `--partition-table-file`
  option for its existing role of overriding the layout of other
  commands:
  - `convert-table <in> <out>` — convert a partition table between CSV
    and binary, offline. Format is auto-detected on input and inferred
    from the output extension (`.csv`/`.bin`) or `--format`.
  - `print-table [file]` — pretty-print a partition table from a CSV or
    binary file (offline), or from the device when no file is given.
  - `dump-table [output]` — read the partition table from the device and
    save it as CSV or binary (default filename
    `{chip}-{mac}-{timestamp}-partition-table.csv`).
  - `write-table <file>` — flash a partition table from a CSV or binary
    file to the device. Requires an explicit file (so it can never read
    the device's current table and write it back to itself), verifies
    the table before flashing (override with `--force`), and warns that
    only the map is replaced — existing partition data is not moved or
    erased.

### Changed
- `list` is now an alias of `print-table` (both print the device's
  partition table identically). Its `--partition-type`,
  `--partition-subtype`, and `--partition-name` flags — which were never
  implemented — have been removed.

### Fixed
- Working with empty or truncated input files now reports a clear error
  instead of a confusing parser failure (e.g. "Partition table is
  missing an end-of-table marker" for a zero-byte image). Empty images,
  app binaries, and bundle ZIPs are rejected up front, as are images too
  small to reach the partition table offset and corrupt (non-ZIP)
  bundles.
- A parsed-but-empty partition table (all-`0xFF` binary region,
  comment-only CSV, etc.) is now rejected across all parse paths rather
  than silently yielding a table with no partitions.
- Loading a partition table CSV that contains bootloader rows (such as one
  produced by `dump-table`) no longer requires re-specifying
  `--primary-bootloader-offset`: the offset embedded in the CSV is
  recovered from the file, so dumped tables round-trip through
  `print-table`, `convert-table`, `write-table`, and `--partition-table-file`
  without extra arguments. The flag still works as an explicit override.

## [v0.2.2] — 2026-06-15

### Added
- `print-image` — inspect a flash image file offline: prints the
  partition table and, for each app partition that contains a valid
  app, the project name, version, IDF version, compile time, ELF
  SHA256, and target chip.
- `print-bundle` — same output for a partition bundle ZIP, driven by
  the embedded `partition_table.csv` and the per-partition `.bin`
  entries.

### Changed
- Bumped `esp-idf-defs` to `~=0.1.3`. `print_partition_table` now takes
  a `(offset, length) -> bytes` accessor instead of an `ESPLoader`
  instance, so the same printing path serves device, image, and bundle
  inspection.

## [v0.2.1] — 2026-06-10

### Changed
- Boot partition state now uses `OtaImageState` for clearer reporting.

## [v0.2.0] — 2026-05-26

### Added
- `create-nvs` and `write-nvs` commands for generating NVS partition
  images from CSV.
- Rich-style boxed traceback formatter for friendlier error output.

### Documentation
- README installation section and command index table.
- Recommend `pipx` over the standalone binary for installation.

## [v0.1.0] — 2026-05-25

### Added
- Initial release.

[v1.11.0]: https://github.com/nebkat/idftool/releases/tag/v1.11.0
[v1.10.0]: https://github.com/nebkat/idftool/releases/tag/v1.10.0
[v1.10.0-beta.1]: https://github.com/nebkat/idftool/releases/tag/v1.10.0-beta.1
[v1.9.1]: https://github.com/nebkat/idftool/releases/tag/v1.9.1
[v1.9.0]: https://github.com/nebkat/idftool/releases/tag/v1.9.0
[v1.8.0]: https://github.com/nebkat/idftool/releases/tag/v1.8.0
[v1.7.0]: https://github.com/nebkat/idftool/releases/tag/v1.7.0
[v1.6.3]: https://github.com/nebkat/idftool/releases/tag/v1.6.3
[v1.6.2]: https://github.com/nebkat/idftool/releases/tag/v1.6.2
[v1.6.1]: https://github.com/nebkat/idftool/releases/tag/v1.6.1
[v1.6.0]: https://github.com/nebkat/idftool/releases/tag/v1.6.0
[v1.5.0]: https://github.com/nebkat/idftool/releases/tag/v1.5.0
[v1.4.0]: https://github.com/nebkat/idftool/releases/tag/v1.4.0
[v1.3.1]: https://github.com/nebkat/idftool/releases/tag/v1.3.1
[v1.3.0]: https://github.com/nebkat/idftool/releases/tag/v1.3.0
[v1.2.0]: https://github.com/nebkat/idftool/releases/tag/v1.2.0
[v1.1.0]: https://github.com/nebkat/idftool/releases/tag/v1.1.0
[v1.0.0]: https://github.com/nebkat/idftool/releases/tag/v1.0.0
[v0.10.0]: https://github.com/nebkat/idftool/releases/tag/v0.10.0
[v0.9.0]: https://github.com/nebkat/idftool/releases/tag/v0.9.0
[v0.8.1]: https://github.com/nebkat/idftool/releases/tag/v0.8.1
[v0.8.0]: https://github.com/nebkat/idftool/releases/tag/v0.8.0
[v0.7.0]: https://github.com/nebkat/idftool/releases/tag/v0.7.0
[v0.6.1]: https://github.com/nebkat/idftool/releases/tag/v0.6.1
[v0.6.0]: https://github.com/nebkat/idftool/releases/tag/v0.6.0
[v0.5.1]: https://github.com/nebkat/idftool/releases/tag/v0.5.1
[v0.5.0]: https://github.com/nebkat/idftool/releases/tag/v0.5.0
[v0.3.0]: https://github.com/nebkat/idftool/releases/tag/v0.3.0
[v0.2.2]: https://github.com/nebkat/idftool/releases/tag/v0.2.2
[v0.2.1]: https://github.com/nebkat/idftool/releases/tag/v0.2.1
[v0.2.0]: https://github.com/nebkat/idftool/releases/tag/v0.2.0
[v0.1.0]: https://github.com/nebkat/idftool/releases/tag/v0.1.0
