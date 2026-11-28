"""Pagination and eager-loading contracts for RealBaseManager (#2365).

Covers the bounded defaults for ``all``/``filter_by``/``filter`` (an
omitted limit binds to ``DEFAULT_LIST_LIMIT`` while an explicit
``limit=None`` opts into the legacy unbounded full read), page bounds
handling, invalid page arguments, empty-store behavior, and the
relationship eager-load path.
"""

from __future__ import annotations

import pytest
from sqlalchemy import Column, ForeignKey, Integer, String
from sqlalchemy.orm import DeclarativeBase, relationship

from airunner_services.database.base_manager import (
    DEFAULT_LIST_LIMIT,
    RealBaseManager,
)


class _PagBase(DeclarativeBase):
    pass


class _PagChild(_PagBase):
    __tablename__ = "pag_children"

    id = Column(Integer, primary_key=True)
    parent_id = Column(Integer, ForeignKey("pag_parents.id"))
    name = Column(String)

    def to_dataclass(self):
        return {"id": self.id, "parent_id": self.parent_id, "name": self.name}


class _PagRow(_PagBase):
    __tablename__ = "pag_parents"

    id = Column(Integer, primary_key=True)
    name = Column(String)
    tag = Column(String)

    children = relationship("_PagChild", lazy="raise")

    #: When True, ``to_dataclass`` serializes the relationship, which
    #: only works when the caller eager-loads it (proves no lazy N+1).
    touch_children = False

    def to_dataclass(self):
        row = {"id": self.id, "name": self.name, "tag": self.tag}
        if type(self).touch_children:
            row["children"] = [child.name for child in self.children]
        return row


def _manager(tmp_path, monkeypatch, *, rows: int = 5, tag: str = "x"):
    import airunner_services.database.session as session_mod

    monkeypatch.setenv(
        "AIRUNNER_DATABASE_URL",
        f"sqlite:///{tmp_path / 'paging.sqlite3'}",
    )
    session_mod.reset_engine()
    engine = session_mod._get_engine("default")
    _PagBase.metadata.create_all(engine)
    with session_mod.session_scope() as session:
        for index in range(rows):
            parent = _PagRow(name=f"n{index}", tag=tag)
            parent.children = [_PagChild(name=f"c{index}")]
            session.add(parent)
    return RealBaseManager(_PagRow), session_mod


class TestBoundedDefaults:
    def test_omitted_limit_binds_to_default(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            monkeypatch.setattr(
                "airunner_services.database.base_manager.DEFAULT_LIST_LIMIT",
                3,
            )
            assert len(manager.all()) == 3
            assert len(manager.filter_by(tag="x")) == 3
            assert len(manager.filter(_PagRow.tag == "x")) == 3
        finally:
            session_mod.reset_engine()

    def test_explicit_none_opts_into_full_read(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            monkeypatch.setattr(
                "airunner_services.database.base_manager.DEFAULT_LIST_LIMIT",
                3,
            )
            assert len(manager.all(limit=None)) == 5
            assert len(manager.filter_by(tag="x", limit=None)) == 5
            assert len(manager.filter(_PagRow.tag == "x", limit=None)) == 5
        finally:
            session_mod.reset_engine()

    def test_explicit_limit_and_offset_page(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            page = manager.all(
                limit=2, offset=1, order_clauses=[_PagRow.id.asc()]
            )
            assert [row["name"] for row in page] == ["n1", "n2"]
            tail = manager.filter_by(
                tag="x",
                limit=2,
                offset=4,
                order_clauses=[_PagRow.id.desc()],
            )
            assert [row["name"] for row in tail] == ["n0"]
        finally:
            session_mod.reset_engine()

    def test_default_constant_is_exported(self):
        assert DEFAULT_LIST_LIMIT == 500


class TestEmptyStore:
    def test_empty_store_returns_empty_lists(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch, rows=0)
        try:
            assert manager.all() == []
            assert manager.filter_by(tag="missing") == []
            assert manager.filter(_PagRow.tag == "missing") == []
        finally:
            session_mod.reset_engine()

    def test_empty_store_first_variants_are_none(
        self, tmp_path, monkeypatch
    ):
        manager, session_mod = _manager(tmp_path, monkeypatch, rows=0)
        try:
            assert manager.first() is None
            assert manager.filter_first(_PagRow.tag == "x") is None
            assert manager.filter_by_first(tag="x") is None
        finally:
            session_mod.reset_engine()


class TestInvalidPageArgs:
    def test_nonpositive_limit_falls_back_to_one(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            assert len(manager.all(limit=0)) == 1
            assert len(manager.all(limit=-99)) == 1
        finally:
            session_mod.reset_engine()

    def test_non_numeric_limit_falls_back_to_default(
        self, tmp_path, monkeypatch
    ):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            monkeypatch.setattr(
                "airunner_services.database.base_manager.DEFAULT_LIST_LIMIT",
                3,
            )
            assert len(manager.all(limit="abc")) == 3
        finally:
            session_mod.reset_engine()

    def test_huge_limit_is_clamped(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            monkeypatch.setattr(
                "airunner_services.database.base_manager.DEFAULT_LIST_LIMIT",
                2,
            )
            assert len(manager.all(limit=10**9)) == 5
            monkeypatch.setattr(
                "airunner_services.database.base_manager.DEFAULT_LIST_LIMIT",
                1,
            )
            assert len(manager.all(limit=10**9)) == 5
        finally:
            session_mod.reset_engine()

    def test_negative_offset_starts_from_beginning(
        self, tmp_path, monkeypatch
    ):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            page = manager.all(
                limit=2, offset=-5, order_clauses=[_PagRow.id.asc()]
            )
            assert [row["name"] for row in page] == ["n0", "n1"]
        finally:
            session_mod.reset_engine()

    def test_non_numeric_offset_is_ignored(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            page = manager.all(
                limit=2, offset="abc", order_clauses=[_PagRow.id.asc()]
            )
            assert [row["name"] for row in page] == ["n0", "n1"]
        finally:
            session_mod.reset_engine()

    def test_offset_past_end_is_empty(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            assert manager.all(limit=2, offset=100) == []
        finally:
            session_mod.reset_engine()


class TestEagerLoading:
    def test_eager_load_relationship(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch, rows=2)
        _PagRow.touch_children = True
        try:
            # lazy="raise" plus detached (expunged) rows: serialization
            # only succeeds when the relationship was eager-loaded.
            rows = manager.all(eager_load=["children"])
            assert [row["name"] for row in rows] == ["n0", "n1"]
            assert rows[0]["children"] == ["c0"]
            first = manager.filter_first(
                _PagRow.name == "n0", eager_load=["children"]
            )
            assert first["name"] == "n0"
            assert first["children"] == ["c0"]
            by_first = manager.filter_by_first(
                name="n1", eager_load=["children"]
            )
            assert by_first["name"] == "n1"
            assert by_first["children"] == ["c1"]
            # Without eager loading the same serialization fails closed
            # (manager error path) instead of issuing N+1 lazy loads.
            assert manager.all() == []
        finally:
            _PagRow.touch_children = False
            session_mod.reset_engine()

    def test_unknown_relationship_still_returns_rows(
        self, tmp_path, monkeypatch
    ):
        manager, session_mod = _manager(tmp_path, monkeypatch, rows=2)
        try:
            rows = manager.all(eager_load=["no_such_relation"])
            assert len(rows) == 2
        finally:
            session_mod.reset_engine()


class TestFilterByContract:
    def test_positional_filters_are_rejected(self, tmp_path, monkeypatch):
        manager, session_mod = _manager(tmp_path, monkeypatch)
        try:
            with pytest.raises(TypeError):
                manager.filter_by("name")
        finally:
            session_mod.reset_engine()
