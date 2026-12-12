import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN

PID = "/api/tabs/control/pid"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff" + b"\x00" * 32
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 32


def test_no_image_at_first(client: TestClient) -> None:
    assert client.get(PID).status_code == 404


@pytest.mark.parametrize(
    ("content", "media_type"),
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (WEBP, "image/webp")],
)
def test_valid_image_is_stored_and_served(
    client: TestClient, content: bytes, media_type: str
) -> None:
    assert client.put(PID, content=content).status_code == 204

    response = client.get(PID)
    assert response.status_code == 200
    assert response.content == content
    assert response.headers["content-type"] == media_type


@pytest.mark.parametrize("content", [b"<svg onload='alert(1)'></svg>", b"not an image", b""])
def test_other_content_is_refused_even_with_an_image_type(
    client: TestClient, content: bytes
) -> None:
    response = client.put(PID, content=content, headers={"content-type": "image/png"})
    assert response.status_code == 415
    assert client.get(PID).status_code == 404


def test_image_over_the_limit_is_refused(client: TestClient) -> None:
    assert client.put(PID, content=PNG + b"\x00" * 1024).status_code == 413
    assert client.get(PID).status_code == 404


def test_new_image_replaces_the_old_one_and_notifies_screens(client: TestClient) -> None:
    client.put(PID, content=PNG)
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        client.put(PID, content=JPEG)
        assert screen.receive_json() == {"type": "pid_changed", "tab_id": "control"}
    assert client.get(PID).content == JPEG


@pytest.mark.parametrize("tab_id", ["checklist", "data", "unknown"])
def test_only_the_control_tab_has_a_pid(client: TestClient, tab_id: str) -> None:
    assert client.put(f"/api/tabs/{tab_id}/pid", content=PNG).status_code == 404
    assert client.get(f"/api/tabs/{tab_id}/pid").status_code == 404
