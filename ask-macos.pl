#!/usr/bin/perl
#
# Asks the macOS driver of a Broadcom Wi-Fi chip what it allows in each country:
# the version of the country's rules, the channels, and the highest power.
#
#   perl ask-macos.pl [COUNTRY...] > macos.tsv
#
# Without COUNTRY (two letters, like FR), it asks for every country in iso3166.tab, a public
# list that must then be next to this program or in /usr/share/zoneinfo.
#
# Run it as root in macOS recovery (Utilities > Terminal). It is in perl because recovery has
# no Python, and uses only the few modules recovery has. Wi-Fi is disconnected. Scans are
# blocked while another country is set, and the first country is put back at the end.
#
# Output: one line per channel, columns separated by tabs, the same as ask-linux.py:
#   country  version  band (GHz)  width (MHz)  centre channel  highest power (dBm, per antenna)
# A refused channel has "refused: reason" as its power. A refused country, or one without any
# channel, has a single line: country, version, reason. The last line says "# Complete".

use strict;
use warnings;
use Errno qw(EACCES EPERM ETIMEDOUT);
use File::Basename qw(dirname);

# Apple's request to a Wi-Fi driver: apple80211_ioctl.h, in the Mac OS X 10.5 SDK
use constant {
    SIOCSA80211                  => 0x802869c8,
    SIOCGA80211                  => 0xc02869c9,
    APPLE80211_IOC_CARD_SPECIFIC => 0xffffffff,
};

# Broadcom's commands: wlioctl_defs.h, in Android's bcmdhd driver
use constant {
    WLC_GET_REVINFO      => 98,
    WLC_SET_SCANSUPPRESS => 116,
    WLC_GET_VAR          => 262,
    WLC_SET_VAR          => 263,
};

# How a channel is written in 16 bits: brcmu_d11.h, in Linux (D11AC format).
use constant {
    CHANSPEC_CENTRE   => 0x00ff,
    CHANSPEC_SIDEBAND => 0x0700,
    CHANSPEC_WIDTH    => 0x3800,
    CHANSPEC_BAND     => 0xc000,
};
my %WIDTH_MHZ = (0x1000 => 20, 0x1800 => 40, 0x2000 => 80, 0x2800 => 160);
my %BAND_GHZ  = (0x0000 => "2.4", 0xc000 => "5");

use constant DRIVER_CHOOSES => -1;    # as a version: "use the one meant for this computer"
use constant EPWROFF => 82;           # macOS error: "Device power is off"

my $AIRPORT = "/System/Library/PrivateFrameworks/Apple80211.framework/Resources/airport";

my ($socket, $interface);

# --- Talking to the driver ---------------------------------------------------------------

# Sends one Broadcom command. Returns the driver's answer, or undef with the reason in $!.
sub command {
    my ($request, $command, $data) = @_;

    # apple80211_ioctl.h, Mac OS X 10.5 SDK:
    # struct apple80211req {
    #     char      req_if_name[16];  // 16 bytes: interface
    #     int       req_type;         //  4 bytes
    #     int       req_val;          //  4 bytes: here, Broadcom's command
    #     u_int32_t req_len;          //  4 bytes: size of the data
    #                                 //  4 bytes: empty, to align the pointer
    #     void     *req_data;         //  8 bytes: the driver writes its answer there too
    # };                              // 40 bytes
    my $apple80211req = pack("a16 L l L x4 P",
        $interface, APPLE80211_IOC_CARD_SPECIFIC, $command, length $data, $data);
    return defined ioctl($socket, $request, $apple80211req) ? $data : undef;
}

sub get_variable {
    my ($name, $size) = @_;

    # bcm_mkiovar() in bcmutils.c, Android's bcmdhd driver:
    #     char name[];   // the name, then a zero byte
    #     char data[];   // the value. When reading: free space for the answer
    return command(SIOCGA80211, WLC_GET_VAR, pack("a$size", "$name\0"));
}

sub set_variable {
    my ($name, $value) = @_;
    return defined command(SIOCSA80211, WLC_SET_VAR, "$name\0$value");
}

# --- Questions ---------------------------------------------------------------------------

sub get_country {
    my $answer = get_variable("country", 12) // return;

    # wlioctl.h, Android's bcmdhd driver:
    # typedef struct wl_country {
    #     char  country_abbrev[4];  //  4 bytes: country announced to others
    #     int32 rev;                //  4 bytes: version of the rules, -1 = the driver chooses
    #     char  ccode[4];           //  4 bytes: country whose rules are used
    # } wl_country_t;               // 12 bytes
    my ($announced, $version, $rules) = unpack("Z4 l Z4", $answer);
    return { announced => $announced, version => $version, rules => $rules };
}

sub set_country {
    my ($country) = @_;

    # wl_country_t, see get_country
    return set_variable("country", pack("a4 l a4", @$country{qw(announced version rules)}));
}

# The channels allowed in the current country, once each: a wide channel is listed several
# times, once for each 20 MHz part that can be its main one, with the same power.
sub allowed_channels {
    my $answer = get_variable("chanspecs", 1536) // die "The driver gives no channel list: $!\n";

    # wlioctl.h, Android's bcmdhd driver:
    # typedef struct wl_uint32_list {
    #     uint32 count;       // 4 bytes
    #     uint32 element[];   // 4 bytes for each channel
    # } wl_uint32_list_t;
    my ($count, @chanspecs) = unpack("L L*", $answer);
    my %seen;
    return grep { !$seen{ $_ & ~CHANSPEC_SIDEBAND }++ } @chanspecs[0 .. $count - 1];
}

# Goes to a channel and returns its highest power for each antenna, in dBm.
sub highest_power {
    my ($chanspec) = @_;

    # int, 4 bytes
    set_variable("chanspec", pack("L", $chanspec)) or return;

    for (1 .. 40) {
        my $answer = get_variable("txpwr_target_max", 64) // return;

        # wlioctl.h, Android's bcmdhd driver. Packed, so without alignment:
        # typedef struct {
        #     int32      version;    //  4 bytes
        #     chanspec_t chanspec;   //  2 bytes: channel of this answer
        #     int8       txpwr[4];   //  4 bytes: power of each antenna, in 1/4 dBm
        #     uint8      rf_cores;   //  1 byte:  number of antennas in use
        # } txpwr_target_max_t;      // 11 bytes
        my (undef, $answered, @powers) = unpack("l S c4 C", $answer);
        my $antennas = pop @powers;
        return map { $_ / 4 } @powers[0 .. $antennas - 1] if $answered == $chanspec;
        select(undef, undef, undef, 0.05);    # not there yet: wait 50 ms
    }
    $! = ETIMEDOUT;
    return;
}

sub driver_version {
    my $answer = get_variable("ver", 256) // return "unknown";

    # char[], text ended by a zero byte
    my $version = unpack("Z*", $answer);
    $version =~ s/[^ -~]+/ /g;    # line ends would break the output
    return $version;
}

# --- Preparation -------------------------------------------------------------------------

# The Wi-Fi interface is the one whose driver knows Broadcom's commands.
sub find_interface {
    for (1 .. 25) {
        for my $candidate (grep { /^en\d+$/ } split " ", `/sbin/ifconfig -l`) {
            $interface = $candidate;
            return if get_country();
            die "$candidate: the driver refuses to answer: $!\n" if $! == EPERM || $! == EACCES;
        }
        sleep 1;    # just after the start, the driver may not be ready
    }
    die "No Broadcom Wi-Fi interface found\n";
}

# While scans are blocked (1), macOS can't start one by itself. A scan sends on the allowed
# channels, so none may start while another country is set. 0 allows them again.
sub block_scans {
    my ($blocked) = @_;

    # int, 4 bytes
    return defined command(SIOCSA80211, WLC_SET_SCANSUPPRESS, pack("L", $blocked));
}

# "mpc" is minimum power consumption: when 1, an idle chip switches itself off.
sub stay_on {
    my ($on) = @_;

    # int, 4 bytes
    return set_variable("mpc", pack("L", $on ? 0 : 1));
}

# The chip only knows its powers when it is on. A scan in the first country switches it on.
sub switch_chip_on {
    my ($first_country) = @_;
    system("/sbin/ifconfig", $interface, "up");
    set_country($first_country);
    block_scans(0);
    stay_on(1);
    `$AIRPORT $interface -s 2>&1`;
    block_scans(1) or die "Scans can't be blocked ($!): stopping before changing the country\n";
    `$AIRPORT $interface -z 2>&1`;    # leave the network: a connected chip stays on its channel
}

sub iso_countries {
    for my $file (dirname($0) . "/iso3166.tab", "/usr/share/zoneinfo/iso3166.tab") {
        open(my $list, "<", $file) or next;
        return map { /^([A-Z]{2})\t/ ? $1 : () } <$list>;
    }
    die "iso3166.tab not found: copy it next to this program, or name the countries\n";
}

# --- Output ------------------------------------------------------------------------------

sub describe {
    my ($chanspec) = @_;
    return (
        $BAND_GHZ{ $chanspec & CHANSPEC_BAND }   // "?",
        $WIDTH_MHZ{ $chanspec & CHANSPEC_WIDTH } // "?",
        $chanspec & CHANSPEC_CENTRE,
    );
}

sub print_row { print join("\t", @_), "\n" }

sub print_description {
    my $macos = `/usr/bin/sw_vers -productVersion` || "unknown\n";
    my $driver = driver_version();
    print "# macOS: $macos", "# Driver: $driver\n";

    if (defined(my $answer = command(SIOCGA80211, WLC_GET_REVINFO, "\0" x 128))) {
        # wlioctl.h, Android's bcmdhd driver. Only the first 7 of its 17 members:
        # typedef struct wlc_rev_info {
        #     uint vendorid;      // 4 bytes
        #     uint deviceid;      // 4 bytes
        #     uint radiorev;      // 4 bytes
        #     uint chiprev;       // 4 bytes
        #     uint corerev;       // 4 bytes
        #     uint boardid;       // 4 bytes
        #     uint boardvendor;   // 4 bytes
        #     ...
        # } wlc_rev_info_t;
        my @info = unpack("L7", $answer);
        printf "# Chip: %04x:%04x, board: %04x:%04x\n", @info[ 0, 1, 6, 5 ];
    }
}

sub print_country {
    my ($code, $first_country) = @_;
    my $wanted = { announced => $code, version => DRIVER_CHOOSES, rules => $code };
    if (!set_country($wanted)) {
        print_row($code, "-", "refused: $!");
        return;
    }
    my $used    = get_country() or die "The driver no longer answers: $!\n";
    my $version = "$used->{rules}/$used->{version}";

    my @chanspecs = allowed_channels();
    print_row($code, $version, "no channel allowed") if !@chanspecs;
    for my $chanspec (@chanspecs) {
        my @powers = highest_power($chanspec);
        if (!@powers && $! == EPWROFF) {    # the chip fell asleep: try once more
            switch_chip_on($first_country);
            set_country($wanted);
            @powers = highest_power($chanspec);
        }
        my $power = @powers ? join("/", @powers) : "refused: $!";
        print_row($code, $version, describe($chanspec), $power);
    }
}

# --- Main --------------------------------------------------------------------------------

my @countries = @ARGV ? map { uc } @ARGV : iso_countries();

$| = 1;
socket($socket, 2, 2, 0) or die "No socket: $!\n";    # AF_INET, SOCK_DGRAM
find_interface();
my $first_country = get_country();

local $SIG{INT} = local $SIG{TERM} = sub { die "Stopped\n" };
my $finished = eval {
    print_description();
    switch_chip_on($first_country);
    print_country($_, $first_country) for @countries;
    1;
};
my $problem = $@;

set_country($first_country);
stay_on(0);
block_scans(0);

print $finished ? "# Complete\n" : "# Incomplete: $problem";
exit($finished ? 0 : 1);
