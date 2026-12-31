package FakeDriver;

# Replaces ioctl() and the macOS commands, so that ask-macos.pl runs on Linux without a Mac.
# FAKE_DRIVER=sleepy: the chip switches itself off once. =locked: the driver refuses everything.

use strict;
use warnings;
use Errno qw(EINVAL ENXIO EPERM);

use constant EPWROFF => 82;
my $behaviour = $ENV{FAKE_DRIVER} // "";
my %state = (country => pack("a4 l a4", "FR", 204, "FR"), chanspec => 0x1001, scans => 1, on => 0);
my $power_answers = 0;

# FR and DE, each with one wide channel listed twice (its two possible main channels).
my %CHANSPECS = (FR => [ 0x1001, 0xd024, 0xd826, 0xd926, 0xe02a ], DE => [ 0x1001, 0xd024 ]);
my %POWER = (0x1001 => 46, 0xd024 => 49, 0xd826 => 49, 0xe02a => 53);

sub answer {
    my ($name) = @_;
    my $rules = unpack("x8 Z4", $state{country});
    return $state{country}                                if $name eq "country";
    return "wl0: fake driver\n\0"                         if $name eq "ver";
    my @chanspecs = @{ $CHANSPECS{$rules} };
    return pack("L*", scalar @chanspecs, @chanspecs)      if $name eq "chanspecs";
    die "unexpected question: $name" if $name ne "txpwr_target_max";
    $state{on} = 0 if $behaviour eq "sleepy" && ++$power_answers == 3;
    if (!$state{on}) { $! = EPWROFF; return }
    return pack("l S c4 C", 0, $state{chanspec}, ($POWER{ $state{chanspec} }) x 3, 0, 3);
}

sub change {
    my ($name, $value) = @_;
    if ($name eq "country") {
        my ($announced, $version, $rules) = unpack("Z4 l Z4", $value);
        die "scans allowed while in $rules" if $rules ne "FR" && $state{scans};
        if (!$CHANSPECS{$rules}) { $! = EINVAL; return }
        $state{country} = pack("a4 l a4", $announced, 204, $rules);
    }
    elsif ($name eq "chanspec") { $state{chanspec} = unpack("L", $value) }
    elsif ($name ne "mpc") { die "unexpected change: $name" }
    return "";
}

*CORE::GLOBAL::ioctl = sub (*$$) {
    my ($request, $apple80211req) = @_[ 1, 2 ];
    my ($interface, $type, $command, $length, $address) = unpack("Z16 L l L x4 Q", $apple80211req);
    die "wrong request" if length $apple80211req != 40 || $type != 0xffffffff;
    if ($interface ne "en1") { $! = ENXIO; return }
    if ($behaviour eq "locked") { $! = EPERM; return }

    my $data = unpack("P$length", pack("Q", $address));
    my ($name, $value) = $data =~ /^([a-z_]+)\0(.*)/s;
    my $result
        = $command == 262 ? answer($name)
        : $command == 263 ? change($name, $value)
        : $command == 98  ? pack("L7", 0x14e4, 0x43ba, 0, 0, 0, 0x152, 0x106b)
        : $command == 116 ? do { $state{scans} = !unpack("L", $data); "" }
        :                   die "unexpected command $command";
    return if !defined $result;

    # The driver writes its answer in the program's memory. This is how to do it from perl.
    open(my $memory, "+<:raw", "/proc/self/mem") or die $!;
    sysseek($memory, $address, 0);
    syswrite($memory, $result);
    return "0 but true";
};
*CORE::GLOBAL::readpipe = sub {
    my ($command) = @_;
    return "lo0 en0 en1\n" if $command =~ /ifconfig -l/;
    return "12.6\n" if $command =~ /sw_vers/;
    die "scan while scans are blocked" if $command =~ / -s / && !$state{scans};
    $state{on} = 1 if $command =~ / -s /;
    return "";
};
*CORE::GLOBAL::system = sub { 0 };

1;
