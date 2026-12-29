"""Tests for suggestions module."""

from pathlib import Path

import pytest

from refcheck.rules import Rules
from refcheck.scan_scope import ScanScope
from refcheck.suggestions import FileSuggestions


class TestFileSuggestions:
    """Tests for FileSuggestions class."""

    @pytest.fixture
    def suggestions(self, temp_dir):
        return FileSuggestions(ScanScope(root_dir=temp_dir, exclude_dirs={'.git', 'node_modules'}, exclude_patterns=[]))

    def test_build_file_index(self, temp_dir, suggestions):
        (temp_dir / 'src').mkdir()
        (temp_dir / 'src' / 'main.py').touch()
        (temp_dir / 'src' / 'utils.py').touch()
        (temp_dir / 'README.md').touch()

        index = suggestions.build_file_index()

        assert Path('src/main.py') in index
        assert Path('src/utils.py') in index
        assert Path('README.md') in index

    def test_find_similar_files_basename_match(self, temp_dir, suggestions):
        (temp_dir / 'lib').mkdir()
        (temp_dir / 'lib' / 'utils.sh').touch()

        similar = suggestions.find_similar_files('old/path/utils.sh', Rules())

        assert any('utils.sh' in s and 'basename match' in s for s in similar)

    @pytest.mark.parametrize(
        ('other_files', 'expected'),
        [
            pytest.param(['lib/utils.sh'], ['lib/utils.sh (basename match)'], id='another file left'),
            pytest.param([], [], id='nothing else left'),
        ],
    )
    def test_the_file_citing_the_reference_is_never_its_own_match(self, temp_dir, suggestions, other_files, expected):
        for name in ['bin/utils.sh', *other_files]:
            (temp_dir / name).parent.mkdir(parents=True, exist_ok=True)
            (temp_dir / name).touch()

        assert suggestions.find_similar_files('old/utils.sh', Rules(), 'bin/utils.sh') == expected

    def test_find_similar_files_name_variant(self, temp_dir, suggestions):
        (temp_dir / 'my-script.sh').touch()

        similar = suggestions.find_similar_files('my_script.sh', Rules())

        assert any('my-script.sh' in s and 'name variant' in s for s in similar)

    def test_find_similar_files_underscore_to_hyphen(self, temp_dir, suggestions):
        (temp_dir / 'some_file.py').touch()

        similar = suggestions.find_similar_files('some-file.py', Rules())

        assert any('some_file.py' in s and 'name variant' in s for s in similar)

    def test_find_similar_files_directory_mapping(self, temp_dir, suggestions):
        (temp_dir / 'new' / 'path').mkdir(parents=True)
        (temp_dir / 'new' / 'path' / 'script.sh').touch()

        rules = Rules(directory_mappings={'old/path/': 'new/path/'})
        similar = suggestions.find_similar_files('old/path/script.sh', rules)

        assert any('new/path/script.sh' in s and 'known mapping' in s for s in similar)

    def test_find_similar_files_file_mapping(self, temp_dir, suggestions):
        (temp_dir / 'new-name.sh').touch()

        rules = Rules(file_mappings={'old-name.sh': 'new-name.sh'})
        similar = suggestions.find_similar_files('path/old-name.sh', rules)

        assert any('new-name.sh' in s and 'known mapping' in s for s in similar)

    def test_find_similar_files_limits_results(self, temp_dir, suggestions):
        for i in range(10):
            (temp_dir / f'update{i}.sh').touch()

        similar = suggestions.find_similar_files('update.sh', Rules())

        assert len(similar) <= 5
