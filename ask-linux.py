#!/usr/bin/python3 -I
"""Asks a Broadcom Wi-Fi chip under Linux what it allows in each country, for given versions of
the country's rules: the channels, and the highest power.

  sudo ./ask-linux.py > linux.tsv                          every country, the usual versions
  sudo ./ask-linux.py --versions 0-5,261 FR DE > linux.tsv

For chips that use the brcmfmac driver. Wi-Fi is disconnected during the test. Scans are blocked
while another country is set, and the first country is put back at the end.

Output: one line per channel, columns separated by tabs, the same as ask-macos.pl:
  country  version  band (GHz)  width (MHz)  centre channel  highest power (dBm, per antenna)
A refused channel has "refused: reason" as its power. A refused country, or one without any
channel, has a single line: country, version, reason. The last line says "# Complete".
It contains no network name, MAC address or serial number.
"""
import argparse
import contextlib
import os
import platform
import shutil
import signal
import struct
import subprocess
import sys
import time
from collections.abc import Generator
from pathlib import Path

# After a disconnection, Linux may set the country itself. Wait until that is done.
SETTLE_SECONDS = 3

# On a BCM43602, the other versions tried for FR, DE, JP and US (256-258, 260, 512-515, 768-771)
# gave the same answers as one of these.
USUAL_VERSIONS = "0-5,259,261"
ALL_VERSIONS = "0-1023"

ISO_COUNTRIES = Path("/usr/share/zoneinfo/iso3166.tab")

# How brcmfmac lets root send commands to the chip: vendor.h, in Linux.
BROADCOM_OUI = "0x001018"
BRCMF_VNDR_CMDS_DCMD = "0x1"
BRCMF_NLATTR_DATA = 2

# Broadcom's commands: wlioctl_defs.h, in Android's bcmdhd driver.
WLC_UP = 2
WLC_DOWN = 3
WLC_SET_SCANSUPPRESS = 116
WLC_GET_VAR = 262
WLC_SET_VAR = 263

# How a channel is written in 16 bits: brcmu_d11.h, in Linux (D11AC format).
CHANSPEC_CENTRE = 0x00FF
CHANSPEC_SIDEBAND = 0x0700
CHANSPEC_WIDTH = 0x3800
CHANSPEC_BAND = 0xC000
WIDTH_MHZ = {0x1000: "20", 0x1800: "40", 0x2000: "80", 0x2800: "160"}
BAND_GHZ = {0x0000: "2.4", 0xC000: "5"}

# Country announced to others, version of the rules, country whose rules are used
Country = tuple[str, int, str]


class Refused(Exception):
    """The chip or its driver refused a command."""


def run(*command: str, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    environment = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
    return subprocess.run(command, input=stdin, capture_output=True, env=environment, check=False)


class Chip:
    """The questions this program asks. All numbers are little-endian."""

    def __init__(self, interface: str) -> None:
        self.interface = interface

    def _command(self, command: int, data: bytes, write: bool = False) -> bytes:
        # vendor.h, Linux's brcmfmac driver:
        # struct brcmf_vndr_dcmd_hdr {
        #     uint cmd;      //  4 bytes: Broadcom's command
        #     int  len;      //  4 bytes: size of the data
        #     uint offset;   //  4 bytes: where the data starts, right after this header
        #     uint set;      //  4 bytes: 1 to write, 0 to read
        #     uint magic;    //  4 bytes: not used
        # };                 // 20 bytes
        header = struct.pack("<IiIII", command, len(data), 20, write, 0)
        result = run("iw", "dev", self.interface, "vendor", "recvbin",
                     BROADCOM_OUI, BRCMF_VNDR_CMDS_DCMD, "-", stdin=header + data)
        if result.returncode:
            raise Refused(result.stderr.decode().strip().removeprefix("command failed: "))
        return netlink_data(result.stdout)

    def _get_variable(self, name: str, size: int) -> bytes:
        # bcm_mkiovar() in bcmutils.c, Android's bcmdhd driver:
        #     char name[];   // the name, then a zero byte
        #     char data[];   // the value. When reading: free space for the answer
        question = name.encode() + b"\0"
        return self._command(WLC_GET_VAR, question.ljust(size, b"\0"))

    def _set_variable(self, name: str, value: bytes) -> None:
        self._command(WLC_SET_VAR, name.encode() + b"\0" + value, write=True)

    def firmware(self) -> str:
        return self._get_variable("ver", 256).split(b"\0")[0].decode("ascii", "replace").strip()

    def country(self) -> Country:
        # wlioctl.h, Android's bcmdhd driver:
        # typedef struct wl_country {
        #     char  country_abbrev[4];  //  4 bytes: country announced to others
        #     int32 rev;                //  4 bytes: version of the rules, -1 = the driver chooses
        #     char  ccode[4];           //  4 bytes: country whose rules are used
        # } wl_country_t;               // 12 bytes
        announced, version, rules = struct.unpack_from("<4si4s", self._get_variable("country", 12))
        return announced.rstrip(b"\0").decode(), version, rules.rstrip(b"\0").decode()

    def set_country(self, announced: str, version: int, rules: str) -> None:
        # wl_country_t, see country()
        self._set_variable("country",
                           struct.pack("<4si4s", announced.encode(), version, rules.encode()))

    def block_scans(self, blocked: bool) -> None:
        """While scans are blocked, none can start by itself. A scan sends on the allowed
        channels, so none may start while another country is set."""
        # int, 4 bytes
        self._command(WLC_SET_SCANSUPPRESS, struct.pack("<I", blocked), write=True)

    def stay_on(self, on: bool) -> None:
        """mpc = minimum power consumption: when 1, an idle chip switches itself off."""
        self._set_variable("mpc", struct.pack("<I", not on))    # int, 4 bytes

    def modes(self) -> dict[str, bytes]:
        """nmode: 802.11n, for 40 MHz channels. vhtmode: 802.11ac, for 80 MHz channels."""
        return {name: self._get_variable(name, 4)[:4] for name in ("nmode", "vhtmode")}

    def set_modes(self, modes: dict[str, bytes]) -> None:
        """The chip has to be down for this."""
        self._command(WLC_DOWN, struct.pack("<I", 1), write=True)    # int, 4 bytes
        try:
            for name, value in modes.items():
                self._set_variable(name, value)
        finally:
            self._command(WLC_UP, struct.pack("<I", 1), write=True)    # int, 4 bytes

    def allowed_channels(self) -> list[int]:
        """The channels of the current country, once each: a wide channel is listed several
        times, once for each 20 MHz part that can be its main one, with the same power."""
        answer = self._get_variable("chanspecs", 1536)

        # wlioctl.h, Android's bcmdhd driver:
        # typedef struct wl_uint32_list {
        #     uint32 count;       // 4 bytes
        #     uint32 element[];   // 4 bytes for each channel
        # } wl_uint32_list_t;
        count, = struct.unpack_from("<I", answer)
        channels: dict[int, int] = {}
        for chanspec in struct.unpack_from(f"<{count}I", answer, 4):
            channels.setdefault(chanspec & ~CHANSPEC_SIDEBAND, chanspec)
        return list(channels.values())

    def highest_power(self, chanspec: int) -> list[float]:
        """Goes to a channel and returns its highest power for each antenna, in dBm."""
        self._set_variable("chanspec", struct.pack("<I", chanspec))    # int, 4 bytes
        for _ in range(40):
            # wlioctl.h, Android's bcmdhd driver. Packed, so without alignment:
            # typedef struct {
            #     int32      version;    //  4 bytes
            #     chanspec_t chanspec;   //  2 bytes: channel of this answer
            #     int8       txpwr[4];   //  4 bytes: power of each antenna, in 1/4 dBm
            #     uint8      rf_cores;   //  1 byte:  number of antennas in use
            # } txpwr_target_max_t;      // 11 bytes
            _, answered, *powers, antennas = struct.unpack_from(
                "<iH4bB", self._get_variable("txpwr_target_max", 64))
            if answered == chanspec:
                return [power / 4 for power in powers[:antennas]]
            time.sleep(0.05)
        raise Refused("the chip did not go to this channel")


def netlink_data(records: bytes) -> bytes:
    """Takes the data out of the driver's answer, a series of netlink records."""
    data, position = b"", 0
    while position + 4 <= len(records):
        # linux/netlink.h:
        # struct nlattr {
        #     __u16 nla_len;    // 2 bytes: size of this header and the data
        #     __u16 nla_type;   // 2 bytes
        # };                    // 4 bytes, then the data
        #                       // 0 to 3 bytes: empty, to align the next record on 4 bytes
        length, kind = struct.unpack_from("<HH", records, position)
        if length < 4:
            raise Refused("unreadable answer")
        if kind & 0x3FFF == BRCMF_NLATTR_DATA:
            data += records[position + 4:position + length]
        position += (length + 3) & ~3
    return data


class StartingState:
    """The chip as it was before the test.

    A country can leave something behind: on a BCM43602, one that allows no channel (AQ/0)
    switches 802.11ac off, and the countries asked after it have no 80 MHz channels. So the
    first country is asked again after each one: its channels must still be the same."""

    def __init__(self, chip: Chip) -> None:
        self.chip = chip
        self.country = chip.country()
        self.modes = chip.modes()
        self.channels = set(chip.allowed_channels())

    def restore(self) -> None:
        self.chip.set_country(*self.country)
        if set(self.chip.allowed_channels()) == self.channels:
            return
        self.chip.set_modes(self.modes)
        self.chip.block_scans(True)    # going down may have forgotten these two
        self.chip.stay_on(True)
        self.chip.set_country(*self.country)
        if set(self.chip.allowed_channels()) != self.channels:
            raise Refused("the first country no longer has the same channels")


@contextlib.contextmanager
def ready_for_questions(interface: str) -> Generator[tuple[Chip, StartingState], None, None]:
    """Disconnects Wi-Fi and keeps the chip on. Puts everything back at the end."""
    chip = Chip(interface)
    start = StartingState(chip)
    network_manager = shutil.which("nmcli")
    try:
        if network_manager:
            run("nmcli", "device", "set", interface, "managed", "no")
        run("ip", "link", "set", interface, "up")
        time.sleep(SETTLE_SECONDS)
        chip.stay_on(True)
        chip.block_scans(True)
        yield chip, start
    finally:
        for undo in (start.restore,
                     lambda: chip.stay_on(False),
                     lambda: chip.block_scans(False)):
            try:
                undo()
            except Refused as reason:
                print(f"Could not put everything back ({reason}): restart the computer",
                      file=sys.stderr)
        if network_manager:
            run("nmcli", "device", "set", interface, "managed", "yes")


def print_row(*columns: object) -> None:
    print(*columns, sep="\t", flush=True)


def print_country(chip: Chip, code: str, version: int) -> None:
    try:
        chip.set_country(code, version, code)
    except Refused as reason:
        print_row(code, f"{code}/{version}", f"refused: {reason}")
        return
    wanted = (code, version, code)
    if chip.country() != wanted:
        print_row(code, f"{code}/{version}", "refused: the chip uses something else")
        return

    chanspecs = chip.allowed_channels()
    if not chanspecs:
        print_row(code, f"{code}/{version}", "no channel allowed")
    for chanspec in chanspecs:
        try:
            power = "/".join(f"{value:g}" for value in chip.highest_power(chanspec))
        except Refused as reason:
            power = f"refused: {reason}"
        print_row(code, f"{code}/{version}",
                  BAND_GHZ.get(chanspec & CHANSPEC_BAND, "?"),
                  WIDTH_MHZ.get(chanspec & CHANSPEC_WIDTH, "?"),
                  chanspec & CHANSPEC_CENTRE, power)
    if chip.country() != wanted:    # Linux sets the country itself when it learns a new one
        sys.exit(f"Something changed the country during {code}/{version}: start again")


def brcmfmac_interface() -> str:
    for device in Path("/sys/class/net").iterdir():
        if (device / "device/driver").resolve().name == "brcmfmac":
            return device.name
    sys.exit("No Wi-Fi interface with the brcmfmac driver")


def iso_countries() -> list[str]:
    lines = ISO_COUNTRIES.read_text().splitlines()
    return [line[:2] for line in lines if not line.startswith("#")]


def version_list(text: str) -> list[int]:
    """"0-3,261" -> [0, 1, 2, 3, 261]"""
    if text == "all":
        text = ALL_VERSIONS
    versions: list[int] = []
    for part in text.split(","):
        first, _, last = part.partition("-")
        versions += range(int(first), int(last or first) + 1)
    return versions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--versions", type=version_list, default=USUAL_VERSIONS, metavar="LIST",
                        help="versions of the rules to try (default: %(default)s), or "
                             f"all: {ALL_VERSIONS}, about 30 seconds for each country")
    parser.add_argument("--interface", help="default: the first brcmfmac one")
    parser.add_argument("countries", nargs="*", metavar="COUNTRY", type=str.upper,
                        help="two letters, like FR (default: all)")
    options = parser.parse_args()
    if os.geteuid():
        sys.exit("Run it with sudo")

    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit("Stopped"))
    with ready_for_questions(options.interface or brcmfmac_interface()) as (chip, start):
        print(f"# Linux: {platform.release()}")
        print(f"# Firmware: {chip.firmware()}")
        for code in options.countries or iso_countries():
            for version in options.versions:
                print_country(chip, code, version)
                start.restore()
    print("# Complete")


if __name__ == "__main__":
    try:
        main()
    except Refused as reason:
        sys.exit(f"The chip or its driver refused: {reason}")
