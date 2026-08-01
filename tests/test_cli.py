import pytest

from ldkk.__main__ import build_parser


@pytest.mark.parametrize(
    "argv",
    [
        ["--state", "/tmp/x.sqlite3", "sync"],
        ["sync", "--state", "/tmp/x.sqlite3"],
    ],
)
def test_shared_options_work_on_both_sides_of_the_subcommand(argv):
    args = build_parser().parse_args(argv)
    assert args.command == "sync"
    assert args.state == "/tmp/x.sqlite3"


def test_a_subcommand_does_not_reset_options_given_before_it():
    """argparse re-applies subparser defaults, which would silently drop
    `--log-level DEBUG` here if the shared options had real defaults."""
    args = build_parser().parse_args(["--log-level", "DEBUG", "sync"])
    assert getattr(args, "log_level", "INFO") == "DEBUG"


def test_defaults_are_absent_rather_than_wrong():
    args = build_parser().parse_args(["sync"])
    assert getattr(args, "state", None) is None
    assert getattr(args, "log_level", "INFO") == "INFO"


def test_sync_defaults():
    args = build_parser().parse_args(["sync"])
    assert args.archive_mode == "all"
    assert args.only == "both"
    assert args.dry_run is False
    assert args.limit is None


def test_a_command_is_required():
    with pytest.raises(SystemExit):
        build_parser().parse_args([])
