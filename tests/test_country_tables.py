#!/usr/bin/python3 -B
"""Tests the three programs without a Mac or a Wi-Fi chip:  ./tests/test_country_tables.py"""
import contextlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import ClassVar
from unittest import mock

HERE = Path(__file__).resolve().parent
PROGRAMS = HERE.parent


def load(filename: str) -> ModuleType:
    name = filename.replace("-", "_").removesuffix(".py")
    loader = SourceFileLoader(name, str(PROGRAMS / filename))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ask_linux = load("ask-linux.py")
compare = load("compare.py")

FRANCE = """\
FR\tFR/204\t2.4\t20\t1\t11.5/11.5/11.5
FR\tFR/204\t5\t20\t36\t12.25/12.25/12.25
FR\tFR/204\t5\t40\t38\t12.25/12.25/12.25
FR\tFR/204\t5\t80\t42\t13.25/13.25/13.25
"""


def ask_macos(*countries: str, behaviour: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["perl", f"-I{HERE}", "-MFakeDriver", PROGRAMS / "ask-macos.pl", *countries],
        capture_output=True, text=True, check=False,
        env=os.environ | {"FAKE_DRIVER": behaviour})


class AskMacos(unittest.TestCase):
    def test_each_channel_once(self) -> None:
        result = ask_macos("FR")
        self.assertEqual(result.stderr, "")
        self.assertIn("# Chip: 14e4:43ba, board: 106b:0152\n", result.stdout)
        self.assertIn(FRANCE, result.stdout)
        self.assertTrue(result.stdout.endswith("# Complete\n"))

    def test_unknown_country(self) -> None:
        self.assertIn("ZZ\t-\trefused: Invalid argument\nDE\tDE/204\t2.4",
                      ask_macos("ZZ", "DE").stdout)

    def test_chip_that_falls_asleep(self) -> None:
        self.assertIn(FRANCE, ask_macos("FR", behaviour="sleepy").stdout)

    def test_driver_that_refuses(self) -> None:
        result = ask_macos("FR", behaviour="locked")
        self.assertEqual(result.stdout, "")
        self.assertIn("refuses to answer: Operation not permitted", result.stderr)


class FakeFirmware:
    """Answers like the chip, in place of the iw command."""
    CHANSPECS: ClassVar[dict[tuple[str, int], list[int]]] = {
        ("FR", 261): [0x1001, 0xD024, 0xD826, 0xD926, 0xE02A], ("AQ", 0): []}
    POWER: ClassVar[dict[int, int]] = {0x1001: 46, 0xD024: 49, 0xD826: 49, 0xE02A: 53}

    def __init__(self) -> None:
        self.country = ("FR", 261)
        self.chanspec = 0x1001
        self.scans_blocked = False
        self.modes = {b"nmode": 1, b"vhtmode": 1}
        self.up = True
        self.can_repair = True
        self.log: list[str] = []

    def run(self, *command: str, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
        self.log.append(" ".join(command))
        if command[0] != "iw":
            return subprocess.CompletedProcess(command, 0)
        number, size, _, write, _ = ask_linux.struct.unpack_from("<IiIII", stdin)
        data = stdin[20:]
        assert size == len(data)
        try:
            answer = self.answer(number, data, write)
        except KeyError:
            error = b"command failed: Invalid argument (-22)\n"
            return subprocess.CompletedProcess(command, 1, b"", error)
        # a record of another kind first, then the data
        records = b"\x06\0\x01\0\0\0\0\0"
        records += ask_linux.struct.pack("<HH", len(answer) + 4, 2) + answer
        return subprocess.CompletedProcess(command, 0, records, b"")

    def answer(self, number: int, data: bytes, write: bool) -> bytes:
        pack = ask_linux.struct.pack
        if number == ask_linux.WLC_SET_SCANSUPPRESS:
            self.scans_blocked = bool(data[0])
            return data
        if number in (ask_linux.WLC_UP, ask_linux.WLC_DOWN):
            self.up = number == ask_linux.WLC_UP
            self.scans_blocked = False
            return data
        name, _, value = data.partition(b"\0")
        if write and name == b"country":
            _, version, rules = ask_linux.struct.unpack("<4si4s", value)
            wanted = (rules.rstrip(b"\0").decode(), version)
            self.CHANSPECS[wanted]
            assert self.scans_blocked or wanted == ("FR", 261)
            self.country = wanted
            if not self.CHANSPECS[wanted]:
                self.modes[b"vhtmode"] = 0    # what the real chip does
        elif name in self.modes and write:
            assert not self.up
            if self.can_repair:
                self.modes[name], = ask_linux.struct.unpack("<I", value)
        elif name in self.modes:
            return pack("<I", self.modes[name])
        elif write and name == b"chanspec":
            self.chanspec, = ask_linux.struct.unpack("<I", value)
        elif name == b"ver":
            return b"wl0: fake firmware\n\0"
        elif name == b"country":
            code, version = self.country
            return pack("<4si4s", code.encode(), version, code.encode())
        elif name == b"chanspecs":
            chanspecs = [chanspec for chanspec in self.CHANSPECS[self.country]
                         if self.modes[b"vhtmode"] or chanspec & 0x3800 != 0x2000]
            return pack(f"<{len(chanspecs) + 1}I", len(chanspecs), *chanspecs)
        elif name == b"txpwr_target_max":
            power = self.POWER[self.chanspec]
            return pack("<iH4bB", 0, self.chanspec, power, power, power, 0, 3)
        else:
            assert name == b"mpc"
        return data


class AskLinux(unittest.TestCase):
    def ask(self, *arguments: str, can_repair: bool = True) -> tuple[FakeFirmware, str]:
        firmware, output = FakeFirmware(), io.StringIO()
        firmware.can_repair = can_repair
        with (mock.patch.object(ask_linux, "run", firmware.run),
              mock.patch.object(ask_linux, "SETTLE_SECONDS", 0),
              mock.patch.object(ask_linux.os, "geteuid", return_value=0),
              mock.patch.object(ask_linux.shutil, "which", return_value="/usr/bin/nmcli"),
              mock.patch("sys.argv", ["ask-linux.py", "--interface", "wlan0", *arguments]),
              contextlib.redirect_stdout(output)):
            ask_linux.main()
        return firmware, output.getvalue()

    def test_same_format_as_macos(self) -> None:
        _, output = self.ask("--versions", "261", "fr")
        self.assertIn(FRANCE.replace("/204", "/261"), output)
        self.assertTrue(output.endswith("# Complete\n"))

    def test_usual_versions(self) -> None:
        _, output = self.ask("FR")
        self.assertIn(FRANCE.replace("/204", "/261"), output)
        self.assertIn("FR\tFR/259\trefused: ", output)
        self.assertNotIn("FR/771", output)

    def test_all_versions(self) -> None:
        _, output = self.ask("--versions", "all", "FR")
        self.assertIn(FRANCE.replace("/204", "/261"), output)
        self.assertIn("FR\tFR/1023\trefused: ", output)

    def test_refused_and_empty_versions(self) -> None:
        _, output = self.ask("--versions", "0-1", "AQ")
        self.assertIn("AQ\tAQ/0\tno channel allowed\n", output)
        self.assertIn("AQ\tAQ/1\trefused: Invalid argument (-22)\n", output)

    def test_country_that_changes_the_chip(self) -> None:
        firmware, output = self.ask("--versions", "0,261", "AQ", "FR")
        self.assertIn(FRANCE.replace("/204", "/261"), output)
        self.assertEqual(firmware.modes, {b"nmode": 1, b"vhtmode": 1})

    def test_country_that_changes_the_chip_for_good(self) -> None:
        with self.assertRaises(ask_linux.Refused), contextlib.redirect_stderr(io.StringIO()):
            self.ask("--versions", "0,261", "AQ", "FR", can_repair=False)

    def test_everything_is_put_back(self) -> None:
        firmware, _ = self.ask("--versions", "0", "AQ")
        self.assertEqual(firmware.country, ("FR", 261))
        self.assertFalse(firmware.scans_blocked)
        self.assertEqual(firmware.log[-1], "nmcli device set wlan0 managed yes")

    def test_version_list(self) -> None:
        self.assertEqual(ask_linux.version_list("0-3,261"), [0, 1, 2, 3, 261])


class Compare(unittest.TestCase):
    def compare(self, linux: str, macos: str = FRANCE, end: str = "# Complete\n") -> str:
        with tempfile.TemporaryDirectory() as folder:
            files = Path(folder, "macos.tsv"), Path(folder, "linux.tsv")
            for file, text in zip(files, (macos, linux)):
                file.write_text("# comment\n" + text + end)
            output = io.StringIO()
            with (mock.patch("sys.argv", ["compare.py", *map(str, files)]),
                  contextlib.redirect_stdout(output)):
                compare.main()
        return output.getvalue()

    def test_same(self) -> None:
        output = self.compare(FRANCE.replace("/204", "/261"))
        self.assertIn("| FR | FR/204 | FR/261 | **same** |", output)
        self.assertIn("Linux version 261: same in 1 of 1 countries", output)

    def test_different(self) -> None:
        linux = ("FR\tFR/2\t2.4\t20\t1\t17.5/17.5/17.5\n"
                 "FR\tFR/2\t5\t20\t36\t12/12.25/12.25\n"
                 "FR\tFR/2\t5\t20\t165\t12/12/12\n")
        self.assertIn("| 2 channels missing, 1 channels more, "
                      "up to 6 dB louder, up to 0.25 dB quieter |", self.compare(linux))

    def test_no_channel_and_refused(self) -> None:
        output = self.compare("FR\tFR/0\tno channel allowed\nFR\tFR/1\trefused: Invalid argument\n")
        self.assertIn("| FR/0 | 4 channels missing |", output)
        self.assertNotIn("FR/1", output)

    def test_refused_channel_is_a_difference(self) -> None:
        refused = FRANCE.replace("13.25/13.25/13.25", "refused: asleep")
        self.assertIn("| 1 refused by Linux |", self.compare(refused))
        self.assertIn("| 1 refused by macOS |", self.compare(FRANCE, macos=refused))
        self.assertIn("| **same** |", self.compare(refused, macos=refused))

    def test_damaged_files_are_errors(self) -> None:
        for linux, end in ((FRANCE, ""), ("FR\tFR/261\t5\t2\n", "# Complete\n")):
            with self.subTest(linux=linux, end=end), self.assertRaises(SystemExit):
                self.compare(linux, end=end)


if __name__ == "__main__":
    unittest.main()
