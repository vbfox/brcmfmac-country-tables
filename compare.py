#!/usr/bin/python3 -I
"""Compares what macOS and Linux answered, country by country, as a Markdown table.

  ./compare.py macos.tsv linux.tsv [--band 5]

The files come from ask-macos.pl and ask-linux.py. "same" means the same channels, at the same
widths, with the same highest power on each antenna. "refused" channels are in the list of allowed
channels, but the chip refused to go there.
"""
import argparse
import collections
import sys
from typing import NamedTuple


class Channel(NamedTuple):
    band: str
    width: str
    centre: str


Powers = tuple[float, ...] | None    # one number per antenna, or None for a refused channel
Channels = dict[Channel, Powers]
Answers = dict[tuple[str, str], Channels]    # for each country and version


def read_answers(path: str) -> Answers:
    """Refused countries are left out. A file that is damaged or cut is an error."""
    answers: Answers = collections.defaultdict(dict)
    with open(path, encoding="ascii") as file:
        lines = file.read().splitlines()
    if not lines or lines[-1] != "# Complete":
        sys.exit(f"{path}: not complete, the last line is not '# Complete'")

    for number, line in enumerate(lines, 1):
        if line.startswith("#"):
            continue
        match line.split("\t"):
            case [country, version, "no channel allowed"]:
                answers[country, version] = {}
            case [_, _, reason] if reason.startswith("refused: "):
                pass
            case [country, version, band, width, centre, power]:
                refused = power.startswith("refused: ")
                powers = None if refused else tuple(map(float, power.split("/")))
                answers[country, version][Channel(band, width, centre)] = powers
            case _:
                sys.exit(f"{path}, line {number}: can't be compared: {line}")
    return answers


def differences(macos: Channels, linux: Channels) -> str:
    """Describes how Linux's channels differ from macOS's. Empty when they are the same."""
    found: list[str] = []
    if missing := macos.keys() - linux.keys():
        found.append(f"{len(missing)} channels missing")
    if extra := linux.keys() - macos.keys():
        found.append(f"{len(extra)} channels more")

    for system, ours, theirs in (("Linux", linux, macos), ("macOS", macos, linux)):
        refused = [channel for channel, powers in ours.items()
                   if powers is None and theirs.get(channel, ()) is not None]
        if refused:
            found.append(f"{len(refused)} refused by {system}")

    both = [(on_linux, on_macos)
            for channel in macos.keys() & linux.keys()
            if (on_linux := linux[channel]) is not None
            and (on_macos := macos[channel]) is not None]
    if any(len(on_linux) != len(on_macos) for on_linux, on_macos in both):
        found.append("not the same number of antennas")
    gaps = [ours - theirs for powers in both for ours, theirs in zip(*powers)]
    if max(gaps, default=0) > 0:
        found.append(f"up to {max(gaps):g} dB louder")
    if min(gaps, default=0) < 0:
        found.append(f"up to {-min(gaps):g} dB quieter")
    return ", ".join(found)


def only_band(channels: Channels, band: str | None) -> Channels:
    return {channel: powers for channel, powers in channels.items() if band in (None, channel.band)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("macos")
    parser.add_argument("linux")
    parser.add_argument("--band", choices=("2.4", "5"), help="compare only this band, in GHz")
    options = parser.parse_args()
    macos_answers = read_answers(options.macos)
    linux_answers = read_answers(options.linux)

    compared: collections.Counter[str] = collections.Counter()
    same: collections.Counter[str] = collections.Counter()
    print("| Country | macOS | Linux | Linux compared with macOS |")
    print("|---|---|---|---|")
    for (country, macos_version), macos in sorted(macos_answers.items()):
        for (linux_country, linux_version), linux in linux_answers.items():
            if linux_country != country:
                continue
            result = differences(only_band(macos, options.band), only_band(linux, options.band))
            number = linux_version.partition("/")[2]
            compared[number] += 1
            same[number] += not result
            print(f"| {country} | {macos_version} | {linux_version} | {result or '**same**'} |")

    print()
    for number in sorted(compared, key=int):
        print(f"Linux version {number}: same in {same[number]} of {compared[number]} countries")


if __name__ == "__main__":
    main()
