# What does a Broadcom Wi-Fi chip allow in each country, in macOS and in Linux?

A Broadcom chip holds several numbered versions of each country's rules: `FR/0`, `FR/2`,
`FR/261`... On a Mac, macOS picks the version meant for the computer. Linux often picks version 0,
which can lack channels. The numbers of macOS and Linux can't be compared directly: the same number
can hold different limits. These programs compare what the versions *do*.

| Program        | Runs on                        | Does                                                   |
|----------------|--------------------------------|--------------------------------------------------------|
| `ask-macos.pl` | macOS recovery, as root        | writes the channels and highest powers that macOS uses |
| `ask-linux.py` | Linux with `brcmfmac`, as root | writes the same for the versions you choose            |
| `compare.py`   | anywhere                       | compares the two files                                 |

They only ask the driver or the chip. They don't read or need any file of Apple or Broadcom.

## Use

You need a Mac with a Broadcom Wi-Fi chip, Linux on it, and a USB stick in FAT32 or exFAT.

**1. Ask macOS.** Nothing is installed or written to the Mac's disk.

- Copy `ask-macos.pl` to the stick, and `/usr/share/zoneinfo/iso3166.tab` next to it.
- Restart. At the chime hold Cmd+Option+R (recovery from the internet), or Cmd+R if macOS is still
  installed.
- Open Utilities > Terminal. `NAME` is the name of the stick:

  ```
  cd /Volumes/NAME
  perl ask-macos.pl > macos.tsv
  tail -1 macos.tsv
  ```

  The last line must be `# Complete`.

**2. Ask Linux**, on the same Mac. It takes about 6 minutes, without Wi-Fi.

```
sudo ./ask-linux.py > linux.tsv
```

**3. Compare.**

```
./compare.py macos.tsv linux.tsv
```

Columns: country, version, band (GHz), width (MHz), centre channel, maximum power the driver asks
for (dBm, per antenna).

## Options

| Program        | Option              | Does                                                                  |
|----------------|---------------------|-----------------------------------------------------------------------|
| `ask-macos.pl` | `FR DE`...          | asks only for these countries. Default: every country of the ISO list |
| `ask-linux.py` | `FR DE`...          | same                                                                  |
| `ask-linux.py` | `--versions LIST`   | versions of the rules to try. Default: `0-5,259,261`                  |
| `ask-linux.py` | `--versions all`    | tries every version from 0 to 1023. About 30 seconds for each country |
| `ask-linux.py` | `--interface NAME`  | Wi-Fi interface. Default: the first one that uses `brcmfmac`          |
| `compare.py`   | `--band 2.4` or `5` | compares only this band. Default: both                                |

For example, a test of a few seconds: `sudo ./ask-linux.py --versions 0,261 FR DE > linux.tsv`

If no version is the same as macOS, try them all for one country:
`sudo ./ask-linux.py --versions all FR > linux.tsv`

## Results

| Computer                           | Chip     | macOS                                         | Linux                                             | Compared                                    |
|------------------------------------|----------|-----------------------------------------------|---------------------------------------------------|---------------------------------------------|
| MacBookPro11,5 (board `106b:0152`) | BCM43602 | [12.6](results/MacBookPro11,5/macos-12.6.tsv) | [7.3.11](results/MacBookPro11,5/linux-7.3.11.tsv) | [table](results/MacBookPro11,5/compared.md) |

On this Mac, macOS uses version 204 nearly everywhere. In 37 countries, Linux's version 261 has the
same channels and the same maximum power. No other version tried matches macOS in a country where
261 doesn't. Version 0, which Linux uses today, matches in none.

Results from other computers are welcome. The files contain no network name, MAC address or serial
number.

## Limits

- Tried only with a BCM43602 (MacBookPro11,5) and macOS 12.6 recovery.
- Run `ask-macos.pl` on the real Mac: in a virtual machine, macOS saw another board number.

## Where the requests come from

| What                                                             | Public source                                           |
|------------------------------------------------------------------|---------------------------------------------------------|
| Request to a macOS Wi-Fi driver (`SIOCGA80211`, "card specific") | `apple80211_ioctl.h`, Mac OS X 10.5 SDK, in Xcode 3.1.4 |
| Broadcom's commands inside a "card specific" request             | `nexutil.c`, Nexmon                                     |
| Broadcom's command numbers                                       | `wlioctl_defs.h`, Android's `bcmdhd` driver             |
| Layout of the answers (`wl_country_t`, `txpwr_target_max_t`...)  | `wlioctl.h`, same driver                                |
| The name `txpwr_target_max`                                      | `wlif_utils.c`, Asuswrt-Merlin router firmware          |
| The names `country`, `chanspecs`, `mpc`, `ver`                   | `brcmfmac`, Linux                                       |
| Name + zero byte + value                                         | `brcmfmac`, Linux                                       |
| Sending a command to the chip in Linux                           | `brcmfmac`, Linux                                       |
| Channel numbers in 16 bits                                       | `brcmu_d11.h`, Linux                                    |

The two least known parts, in programs that already use them:

- Nexmon sends Broadcom's commands to Apple's driver: https://github.com/seemoo-lab/nexmon/blob/ebcfba11a6ec912420bb93c18e884e3dec52be9f/ios_utilities/nexutil/nexutil.c#L381
  This is also described in chapter 3.1 of "One Billion Apples' Secret Sauce" (MobiCom 2018):
  https://arxiv.org/abs/1808.03156
- Asuswrt-Merlin asks `txpwr_target_max`: https://github.com/RMerl/asuswrt-merlin.ng/blob/0c5d53820c788c27a485d83e1d5c6462c60848e9/release/src/router/shared/wlif_utils.c#L2695

The same paper says that macOS now keeps these commands for programs signed by Apple. They worked
as root in macOS 12.6 recovery. They were not tried in a normally started macOS.

Tests, without a Mac or a chip: `./tests/test_country_tables.py`
