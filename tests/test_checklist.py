import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, USERNAME

STEPS = "/api/tabs/checklist/steps"


def add_step(client: TestClient, text: str) -> dict:
    response = client.post(STEPS, json={"text": text})
    assert response.status_code == 201
    return response.json()


def test_steps_are_listed_in_order(client: TestClient) -> None:
    first, second = add_step(client, "Cameras recording"), add_step(client, "Area clear")
    steps = client.get(STEPS).json()
    assert [(step["id"], step["position"]) for step in steps] == [
        (first["id"], 0),
        (second["id"], 1),
    ]
    assert steps[0]["tab_id"] == "checklist"


def test_ticking_records_who_and_when(client: TestClient) -> None:
    step = add_step(client, "Cameras recording")

    ticked = client.patch(f"/api/steps/{step['id']}", json={"checked": True}).json()
    assert ticked["checked_by"] == USERNAME
    assert ticked["checked_at"] is not None

    unticked = client.patch(f"/api/steps/{step['id']}", json={"checked": False}).json()
    assert (unticked["checked_by"], unticked["checked_at"]) == (None, None)


def test_the_browser_cannot_choose_who_ticked(client: TestClient) -> None:
    step = add_step(client, "Cameras recording")
    response = client.patch(
        f"/api/steps/{step['id']}", json={"checked": True, "checked_by": "mallory"}
    )
    assert response.json()["checked_by"] == USERNAME


def test_rewording_a_ticked_step_unticks_it(client: TestClient) -> None:
    step = add_step(client, "Cameras recording")
    client.patch(f"/api/steps/{step['id']}", json={"checked": True})
    changed = client.patch(f"/api/steps/{step['id']}", json={"text": "Both cameras recording"})
    assert (changed.json()["text"], changed.json()["checked_by"]) == (
        "Both cameras recording",
        None,
    )


def test_steps_can_be_moved(client: TestClient) -> None:
    ids = [add_step(client, text)["id"] for text in ("A", "B", "C")]
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        client.patch(f"/api/steps/{ids[2]}", json={"position": 0})
        event = screen.receive_json()
    assert event["type"] == "step_updated"
    assert event["order"] == [ids[2], ids[0], ids[1]]
    assert [step["id"] for step in client.get(STEPS).json()] == event["order"]

    client.patch(f"/api/steps/{ids[2]}", json={"position": 99})
    assert [step["id"] for step in client.get(STEPS).json()][-1] == ids[2]


def test_reset_unticks_every_step(client: TestClient) -> None:
    for text in ("A", "B"):
        client.patch(f"/api/steps/{add_step(client, text)['id']}", json={"checked": True})
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        assert client.post(f"{STEPS}/reset").status_code == 204
        assert screen.receive_json() == {"type": "steps_reset", "tab_id": "checklist"}
    assert all(step["checked_by"] is None for step in client.get(STEPS).json())


def test_steps_can_be_removed(client: TestClient) -> None:
    step = add_step(client, "A")
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        assert client.delete(f"/api/steps/{step['id']}").status_code == 204
        assert screen.receive_json() == {
            "type": "step_removed",
            "id": step["id"],
            "tab_id": "checklist",
        }
    assert client.get(STEPS).json() == []
    assert client.delete(f"/api/steps/{step['id']}").status_code == 404
    assert client.patch(f"/api/steps/{step['id']}", json={"checked": True}).status_code == 404


@pytest.mark.parametrize("text", ["", "   ", "x" * 201])
def test_invalid_text_is_refused(client: TestClient, text: str) -> None:
    assert client.post(STEPS, json={"text": text}).status_code == 422


@pytest.mark.parametrize("tab_id", ["control", "data", "unknown"])
def test_only_the_checklist_tab_has_steps(client: TestClient, tab_id: str) -> None:
    assert client.get(f"/api/tabs/{tab_id}/steps").status_code == 404
    assert client.post(f"/api/tabs/{tab_id}/steps", json={"text": "A"}).status_code == 404
