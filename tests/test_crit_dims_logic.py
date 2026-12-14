"""Tests for crit_dims_logic.py -- no JobDocs/Qt imports needed, so these
run against a bare checkout of this plugin repo on its own.
"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from crit_dims_logic import (  # noqa: E402
    config_path, job_identifiers, link_one, link_status, list_crit_dim_files,
    load_config, normalize_term, save_config, suggest_links,
)


def test_normalize_term_strips_and_lowercases():
    assert normalize_term("  DWG-123  ") == "dwg-123"
    assert normalize_term(None) == ""
    assert normalize_term("") == ""


class TestListCritDimFiles:
    def test_lists_every_file_recursively(self, tmp_path):
        (tmp_path / "DWG-123 Crit Dim.pdf").write_bytes(b"x")
        sub = tmp_path / "Acme"
        sub.mkdir()
        (sub / "30309 Crit Dim.pdf").write_bytes(b"x")
        found = {p.name for p in list_crit_dim_files(str(tmp_path))}
        assert found == {"DWG-123 Crit Dim.pdf", "30309 Crit Dim.pdf"}

    def test_missing_root_returns_nothing(self, tmp_path):
        assert list_crit_dim_files(str(tmp_path / "does_not_exist")) == []

    def test_blank_root_returns_nothing(self):
        assert list_crit_dim_files("") == []

    def test_does_not_descend_into_a_symlinked_subdirectory(self, tmp_path):
        real_elsewhere = tmp_path / "elsewhere"
        real_elsewhere.mkdir()
        (real_elsewhere / "DWG-1 Crit Dim.pdf").write_bytes(b"x")
        root = tmp_path / "root"
        root.mkdir()
        try:
            os.symlink(real_elsewhere, root / "linked", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("can't create symlinks here")
        assert list_crit_dim_files(str(root)) == []


class TestJobIdentifiers:
    def test_collects_job_number_and_drawings(self):
        row = {'job_number': '30309', 'drawings': ['DWG-A', 'DWG-B']}
        assert job_identifiers(row) == ['30309', 'DWG-A', 'DWG-B']

    def test_skips_blank_entries(self):
        row = {'job_number': '  ', 'drawings': ['', '  ', 'DWG-A']}
        assert job_identifiers(row) == ['DWG-A']

    def test_missing_keys_return_nothing(self):
        assert job_identifiers({}) == []


class TestSuggestLinks:
    def test_matches_a_file_named_after_the_job_number(self, tmp_path):
        job_dir = tmp_path / "30309_Bracket"
        job_dir.mkdir()
        row = {'job_number': '30309', 'drawings': [], 'path': str(job_dir)}
        checklist = tmp_path / "30309 Crit Dim.pdf"
        checklist.write_bytes(b"x")

        assert suggest_links([row], [checklist]) == [(row, checklist)]

    def test_matches_a_file_named_after_a_drawing(self, tmp_path):
        job_dir = tmp_path / "30309_Bracket"
        job_dir.mkdir()
        row = {'job_number': '30309', 'drawings': ['DWG-A'], 'path': str(job_dir)}
        checklist = tmp_path / "DWG-A Crit Dim.pdf"
        checklist.write_bytes(b"x")

        assert suggest_links([row], [checklist]) == [(row, checklist)]

    def test_no_match_produces_no_suggestion(self, tmp_path):
        job_dir = tmp_path / "30309_Bracket"
        job_dir.mkdir()
        row = {'job_number': '30309', 'drawings': ['DWG-A'], 'path': str(job_dir)}
        checklist = tmp_path / "unrelated.pdf"
        checklist.write_bytes(b"x")

        assert suggest_links([row], [checklist]) == []

    def test_skips_a_job_row_with_no_real_folder(self, tmp_path):
        row = {'job_number': '30309', 'path': str(tmp_path / "does_not_exist")}
        checklist = tmp_path / "30309.pdf"
        checklist.write_bytes(b"x")
        assert suggest_links([row], [checklist]) == []

    def test_one_job_can_match_multiple_files(self, tmp_path):
        job_dir = tmp_path / "30309_Bracket"
        job_dir.mkdir()
        row = {'job_number': '30309', 'drawings': ['DWG-A'], 'path': str(job_dir)}
        f1 = tmp_path / "30309 Crit Dim.pdf"
        f1.write_bytes(b"x")
        f2 = tmp_path / "DWG-A Crit Dim.pdf"
        f2.write_bytes(b"x")

        result = suggest_links([row], [f1, f2])

        assert {source for _row, source in result} == {f1, f2}


class TestLinkStatus:
    def test_not_linked_when_dest_is_empty(self, tmp_path):
        source = tmp_path / "source.pdf"
        source.write_bytes(b"x")
        assert link_status(source, tmp_path / "dest.pdf") == 'not linked'

    def test_already_linked_for_a_matching_hard_link(self, tmp_path):
        source = tmp_path / "source.pdf"
        source.write_bytes(b"x")
        dest = tmp_path / "dest.pdf"
        os.link(source, dest)
        assert link_status(source, dest) == 'already linked'

    def test_conflict_for_an_unrelated_existing_file(self, tmp_path):
        source = tmp_path / "source.pdf"
        source.write_bytes(b"new")
        dest = tmp_path / "dest.pdf"
        dest.write_bytes(b"something else")
        assert link_status(source, dest) == 'exists (different file)'


class TestLinkOne:
    def test_default_is_hard_link(self, tmp_path):
        source = tmp_path / "source.pdf"
        source.write_bytes(b"crit dim content")
        dest = tmp_path / "job" / "source.pdf"
        dest.parent.mkdir()

        status = link_one(source, dest)

        assert status == 'linked'
        assert not dest.is_symlink()
        assert os.path.samefile(source, dest)
        assert dest.read_bytes() == b"crit dim content"

    def test_recognizes_an_existing_hard_link_as_already_linked(self, tmp_path):
        source = tmp_path / "source.pdf"
        source.write_bytes(b"x")
        dest = tmp_path / "dest.pdf"
        os.link(source, dest)

        assert link_one(source, dest) == 'already linked'

    def test_creates_a_symlink_when_configured(self, tmp_path):
        source = tmp_path / "source.pdf"
        source.write_bytes(b"crit dim content")
        dest = tmp_path / "job" / "source.pdf"
        dest.parent.mkdir()

        try:
            status = link_one(source, dest, 'symbolic')
        except OSError:
            pytest.skip("can't create symlinks here")

        if status == 'failed':
            pytest.skip("symlink creation not permitted in this environment")
        assert status == 'linked'
        assert dest.is_symlink()
        assert dest.read_bytes() == b"crit dim content"

    def test_recognizes_an_existing_symlink_as_already_linked(self, tmp_path):
        source = tmp_path / "source.pdf"
        source.write_bytes(b"x")
        dest = tmp_path / "dest.pdf"
        try:
            os.symlink(source, dest)
        except (OSError, NotImplementedError):
            pytest.skip("can't create symlinks here")

        assert link_one(source, dest, 'symbolic') == 'already linked'

    def test_copies_when_configured(self, tmp_path):
        source = tmp_path / "source.pdf"
        source.write_bytes(b"crit dim content")
        dest = tmp_path / "job" / "source.pdf"
        dest.parent.mkdir()

        status = link_one(source, dest, 'copy')

        assert status == 'linked'
        assert not dest.is_symlink()
        assert not os.path.samefile(source, dest)
        assert dest.read_bytes() == b"crit dim content"

    def test_does_not_overwrite_a_different_existing_file(self, tmp_path):
        source = tmp_path / "source.pdf"
        source.write_bytes(b"new")
        dest = tmp_path / "dest.pdf"
        dest.write_bytes(b"something else already here")

        assert link_one(source, dest) == 'exists (different file)'
        assert dest.read_bytes() == b"something else already here"

    def test_does_not_overwrite_a_hard_link_to_a_different_source(self, tmp_path):
        other_source = tmp_path / "other.pdf"
        other_source.write_bytes(b"a different checklist")
        source = tmp_path / "source.pdf"
        source.write_bytes(b"x")
        dest = tmp_path / "dest.pdf"
        os.link(other_source, dest)

        assert link_one(source, dest) == 'exists (different file)'

    def test_does_not_overwrite_a_symlink_to_a_different_source(self, tmp_path):
        other_source = tmp_path / "other.pdf"
        other_source.write_bytes(b"a different checklist")
        source = tmp_path / "source.pdf"
        source.write_bytes(b"x")
        dest = tmp_path / "dest.pdf"
        try:
            os.symlink(other_source, dest)
        except (OSError, NotImplementedError):
            pytest.skip("can't create symlinks here")

        assert link_one(source, dest, 'symbolic') == 'exists (different file)'


class TestConfig:
    def test_config_path_lives_next_to_this_file(self):
        assert config_path().parent == Path(__file__).resolve().parent.parent

    def test_load_missing_config_returns_empty_dict(self, tmp_path):
        assert load_config(tmp_path / "does_not_exist.json") == {}

    def test_load_non_dict_json_returns_empty_dict(self, tmp_path):
        path = tmp_path / "settings.json"
        path.write_text("[1, 2, 3]", encoding='utf-8')
        assert load_config(path) == {}

    def test_save_then_load_round_trips(self, tmp_path):
        path = tmp_path / "settings.json"
        save_config({'crit_dims_root': r'Z:\Example\Checklists'}, path)
        assert load_config(path) == {'crit_dims_root': r'Z:\Example\Checklists'}
        assert json.loads(path.read_text(encoding='utf-8'))['crit_dims_root'].startswith('Z:')
