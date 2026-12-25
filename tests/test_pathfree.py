"""The helper that takes machine paths out of a text removes the exact paths and nothing else."""
from pathlib import PurePosixPath, PureWindowsPath

from pathfree import without_paths


def test_only_the_exact_path_goes_and_the_rest_of_the_line_stays():
    assert without_paths('read "/srv/vault/app/x.py" in the vault', PurePosixPath("/srv/vault/app")) == 'read "<path>/x.py" in the vault'


def test_a_windows_path_goes_in_both_forms():
    assert without_paths(r"C:\my-vault\app and C:/my-vault/app", PureWindowsPath(r"C:\my-vault\app")) == "<path> and <path>"


def test_a_path_inside_another_goes_whole():
    app = PurePosixPath("/srv/app")
    assert without_paths("/srv/app/venv-inbox/python /srv/app", app, app / "venv-inbox" / "python") == "<path> <path>"


def test_a_relative_or_empty_path_removes_nothing():
    assert without_paths("the vault. a.b", PurePosixPath(""), PurePosixPath("vault")) == "the vault. a.b"
