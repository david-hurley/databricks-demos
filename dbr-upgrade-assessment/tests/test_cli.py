import pytest

from dbr_assess.cli import _parser


def test_cli_defaults_to_16_4_lts():
    args = _parser().parse_args(["--profile", "chosen"])
    assert args.target == "16.4" and not args.llm_endpoint


def test_cli_requires_an_explicit_profile():
    with pytest.raises(SystemExit):
        _parser().parse_args([])
