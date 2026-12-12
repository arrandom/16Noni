"""Text shown for times, levels and inputs."""

APP = "16Nøni"
VERSION = "0.2.0"   # the release tag must match: v0.2.0

DESKTOP_OPTS = [("Desktop", (0, 1))]  # recorded in stereo


def fmt_time(sec):
    """'mm:ss.cc', with a minus sign before zero."""
    sign = "-" if sec < 0 else ""
    sec = abs(sec)
    m = int(sec // 60)
    return f"{sign}{m:02d}:{sec - m * 60:05.2f}"


def db_text(db):
    return "-∞" if db <= -60 else f"{db:+.1f}"


def input_options(nin):
    """Inputs a track can record from: each single input plus adjacent pairs (In 1+2, In 3+4…)."""
    opts = [(f"In {i + 1}", (i,)) for i in range(nin)]
    opts += [(f"In {i + 1}+{i + 2}", (i, i + 1)) for i in range(0, nin - 1, 2)]
    return opts


if __name__ == "__main__":
    print(VERSION)   # used by the build scripts
