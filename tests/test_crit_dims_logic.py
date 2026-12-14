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
    config_path, find_crit_dim_files, link_one, load_config, normalize_term, plan_links, save_config,
)


def test_normalize_term_strips_and_lowercases():
    assert normalize_term("  DWG-123  ") == "dwg-123"
    assert normalize_term(None) == ""
    assert normalize_term("") == ""


class TestFindCritDimFiles:
    def test_matches_case_insensitive_substring(self, tmp_path):
        (tmp_path / "DWG-123 Crit Dim.pdf").write_bytes(b"x")
        (tmp_path / "unrelated.pdf").write_bytes(b"x")
        found = find_crit_dim_files(str(tmp_path), "dwg-123")
        assert [p.name for p in found] == ["DWG-123 Crit Dim.pdf"]

    def test_searches_subdirectories(self, tmp_path):
        sub = tmp_path / "Acme"
        sub.mkdir()
        (sub / "30309 Crit Dim.pdf").write_bytes(b"x")
        found = find_crit_dim_files(str(tmp_path), "30309")
        assert len(found) == 1
        assert found[0].parent == sub

    def test_empty_term_returns_nothing(self, tmp_path):
        (tmp_path / "DWG-123.pdf").write_bytes(b"x")
        assert find_crit_dim_files(str(tmp_path), "") == []
        assert find_crit_dim_files(str(tmp_path), "   ") == []

    def test_missing_root_returns_nothing(self, tmp_path):
        assert find_crit_dim_files(str(tmp_path / "does_not_exist"), "dwg") == []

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
        assert find_crit_dim_files(str(root), "DWG-1") == []


class TestPlanLinks:
    def test_pairs_every_job_with_every_file(self, tmp_path):
        job_a = tmp_path / "job_a"
        job_a.mkdir()
        job_b = tmp_path / "job_b"
        job_b.mkdir()
        files = [tmp_path / "f1.pdf", tmp_path / "f2.pdf"]
        rows = [{'path': str(job_a)}, {'path': str(job_b)}]

        plan = plan_links(rows, files)

        assert len(plan) == 4
        dests = {str(dest) for _row, _source, dest in plan}
        assert str(job_a / "f1.pdf") in dests
        assert str(job_b / "f2.pdf") in dests

    def test_skips_a_job_row_with_no_real_folder(self, tmp_path):
        rows = [{'path': str(tmp_path / "does_not_exist")}]
        plan = plan_links(rows, [tmp_path / "f.pdf"])
        assert plan == []

    def test_skips_a_job_row_with_no_path(self, tmp_path):
        assert plan_links([{'job_number': '123'}], [tmp_path / "f.pdf"]) == []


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
