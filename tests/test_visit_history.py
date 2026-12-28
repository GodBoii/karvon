"""Terminal staff can look up a truck even after it has left the yard."""

import re
from html import unescape

from sqlalchemy import event

from karvon import services
from karvon.models import Driver, Vehicle, Visit
from tests.conftest import gate_in, login


def page_link(html, rel):
    match = re.search(rf'<a rel="{rel}" href="([^"]+)"', html)
    return unescape(match[1]) if match else None


def test_exited_visit_and_navigation(client):
    vid = gate_in(client, plate="DEMO-123")["id"]
    for action in ["request-exit", "pay", "gate-out"]:
        assert client.post(f"/api/v1/visits/{vid}/{action}").is_success
    dashboard = client.get("/?lang=en").text
    assert "DEMO-123" not in dashboard
    assert 'href="/visits"' in dashboard
    result = client.get("/visits?lang=en")
    assert result.status_code == 200
    assert f'href="/visits/{vid}">DEMO-123</a>' in result.text
    assert "Test Driver" in result.text and "Exited" in result.text
    assert "—" not in result.text.split("<tbody>")[1].split("</tbody>")[0]
    assert client.get(f"/visits/{vid}").status_code == 200


def test_history_search_and_database_paging(client):
    with client.app.state.sessionmaker() as s, s.begin():
        driver = Driver(full_name="Example Driver", passport_number="EXAMPLE1")
        for i in range(51):
            s.add(Visit(vehicle=Vehicle(plate_number=f"TEST&{i:02d}"), driver=driver))
        s.add(Visit(vehicle=Vehicle(plate_number="OTHER"), driver=driver))
        s.flush()
        assert len(services.list_visits(s)) == 52  # Existing API and CSV callers stay unpaged.
        engine = s.get_bind()

    captured = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if " from visits " in " ".join(statement.lower().split()):
            captured.append((statement.lower(), parameters))

    event.listen(engine, "before_cursor_execute", record)
    try:
        first = client.get("/visits", params={"q": "test&", "lang": "en"})
        assert first.status_code == 200
        assert "OTHER" not in first.text
        assert len(first.context["visits"]) == 50
        assert first.text.index("TEST&amp;50") < first.text.index("TEST&amp;49")
        assert "TEST&amp;00" not in first.text and page_link(first.text, "prev") is None
        second = client.get(page_link(first.text, "next"))
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert second.status_code == 200
    assert "TEST&amp;00" in second.text and "TEST&amp;01" not in second.text
    assert "OTHER" not in second.text and page_link(second.text, "next") is None
    assert client.get(page_link(second.text, "prev")).text == first.text
    assert len(captured) == 2
    assert all("limit" in stmt and "offset" in stmt for stmt, _ in captured)
    assert [params[-1] for _, params in captured] == [0, 50]

    empty = client.get("/visits", params={"q": "%", "lang": "en"})
    assert empty.status_code == 200 and "No visits found" in empty.text
    assert not empty.context["visits"]


def test_history_requires_login_but_not_a_role(anon_client, demo_client):
    assert anon_client.get("/visits", follow_redirects=False).status_code == 303
    demo_client.post("/logout")
    login(demo_client, "warehouse", "warehouse")
    assert demo_client.get("/visits").status_code == 200


def test_exactly_full_last_page(client):
    with client.app.state.sessionmaker() as s, s.begin():
        driver = Driver(full_name="Example Driver", passport_number="EXAMPLE2")
        for i in range(50):
            s.add(Visit(vehicle=Vehicle(plate_number=f"DEMO-{i:02d}"), driver=driver))
        s.flush()
        assert len(services.list_visits(s)) == 50
    page = client.get("/visits?lang=en")
    assert len(page.context["visits"]) == 50
    assert not page_link(page.text, "next")
    assert not page_link(page.text, "prev")
    assert client.get("/visits?page=0").status_code == 422
    assert client.get("/visits?page=99999999999999999999999").status_code == 422
