"""Unit tests for the managed knowledge file helpers.

_validated_managed_components and _write_leaf_file were extracted
to keep _write_managed_knowledge_file within the long-function
threshold. These tests pin the path policy checks and the
exclusive-create/fsync write with rollback on failure.
"""

import os

import pytest

from airunner_services.llm.tools.rag_tools import (
    _validated_managed_components,
    _write_leaf_file,
    _write_managed_knowledge_file,
)


def test_components_split_and_skip_empties():
    assert _validated_managed_components("/a//b/") == ["a", "b"]


def test_components_reject_relative_path():
    with pytest.raises(ValueError, match="must be absolute"):
        _validated_managed_components("relative/path")


def test_components_reject_dot_parts():
    with pytest.raises(ValueError, match="dot components"):
        _validated_managed_components("/a/../b")


def test_write_leaf_roundtrip(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        _write_leaf_file(fd, "leaf.txt", b"payload")
        assert (tmp_path / "leaf.txt").read_bytes() == b"payload"
    finally:
        os.close(fd)


def test_write_leaf_refuses_overwrite(tmp_path):
    (tmp_path / "leaf.txt").write_bytes(b"existing")
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        with pytest.raises(OSError):
            _write_leaf_file(fd, "leaf.txt", b"new")
    finally:
        os.close(fd)
    assert (tmp_path / "leaf.txt").read_bytes() == b"existing"


def test_write_managed_knowledge_file_end_to_end(tmp_path):
    path = _write_managed_knowledge_file(
        str(tmp_path), "notes", "a.md", "Title", "Body text"
    )
    assert os.path.basename(path) == "a.md"
    content = open(path).read()
    assert "Title: Title" in content
    assert "Body text" in content
