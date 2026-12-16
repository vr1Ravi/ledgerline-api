import uuid


def test_create_client(api):
    r = api.post("/clients", json={"name": "  Mehta Traders  "})
    assert r.status_code == 201
    body = r.json()
    assert body["name"] == "Mehta Traders"
    assert body["gstin"] is None
    uuid.UUID(body["id"])  # raises if it isn't a UUID


def test_get_client(api, client_id):
    r = api.get(f"/clients/{client_id}")
    assert r.status_code == 200
    assert r.json()["id"] == client_id


def test_blank_name_rejected(api):
    assert api.post("/clients", json={"name": "   "}).status_code == 422


def test_unknown_client_404(api):
    assert api.get(f"/clients/{uuid.uuid4()}").status_code == 404


def test_non_uuid_client_422(api):
    assert api.get("/clients/123").status_code == 422
