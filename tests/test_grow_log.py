import csv

import grow


def _setup(tmp_path, monkeypatch, on_list):
    monkeypatch.setattr(grow, "ADDED_LOG", tmp_path / "companies_added.csv")
    monkeypatch.setattr(grow, "load_registry", lambda: ([], set(on_list)))
    monkeypatch.setattr(grow, "_board_titles", lambda: {("greenhouse", "acme"): "Product Ops Analyst"})


def _rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_unchecked_boards_are_logged_and_checked_later(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, {("greenhouse", "acme"), ("lever", "beta"), ("ashby", "gone")})
    added = [dict(company_name="Acme", ats="greenhouse", identifier="acme", india_jobs="3", matching_titles="1"),
             dict(company_name="Beta", ats="lever", identifier="beta", india_jobs="1", matching_titles="0"),
             dict(company_name="Gone", ats="ashby", identifier="gone", india_jobs="1", matching_titles="0")]
    grow.log_added(added, {("lever", "beta"): "yes"}, when="2026-12-26T13:09")
    rows = _rows(grow.ADDED_LOG)
    assert [r["ai_check"] for r in rows] == ["not AI-checked", "yes", "not AI-checked"]

    backlog = grow.unchecked_backlog()
    assert sorted(r["identifier"] for r in backlog) == ["acme", "gone"]
    assert next(r for r in backlog if r["identifier"] == "acme")["examples"] == "Product Ops Analyst"

    grow.log_checked(backlog, {("greenhouse", "acme"): "no"})
    rows = _rows(grow.ADDED_LOG)
    assert len(rows) == 4                                   # earlier rows kept, one appended
    assert rows[-1]["action"] == "ai_checked" and rows[-1]["ai_check"] == "no"
    assert [r["identifier"] for r in grow.unchecked_backlog()] == ["gone"]


def test_removed_or_delisted_boards_leave_the_backlog(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, set())                    # nothing on the list any more
    grow.log_added([dict(company_name="Acme", ats="greenhouse", identifier="acme")], {}, when="x")
    assert grow.unchecked_backlog() == []
