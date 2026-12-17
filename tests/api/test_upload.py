import hashlib
import uuid

from pdf_factory import BANK_TEXT, INVOICE_TEXT, make_pdf

PDF = make_pdf([BANK_TEXT])
LOCKED = make_pdf([INVOICE_TEXT, "page 2"], password="ABCD1234")
ONE_MB = 1024 * 1024


def upload(api, client_id, content, filename="statement.pdf"):
    return api.post(
        f"/clients/{client_id}/documents",
        files={"file": (filename, content, "application/pdf")},
    )


def part_files(settings):
    return list(settings.upload_dir.rglob("*.part"))


def test_valid_pdf(api, client_id, settings):
    r = upload(api, client_id, PDF)
    assert r.status_code == 201
    body = r.json()
    assert body["duplicate"] is False
    assert body["size_bytes"] == len(PDF)
    assert body["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert body["status"] == "ready"
    assert body["page_count"] == 1
    assert body["doc_type"] == "bank_statement"
    assert "path" not in body
    stored = settings.upload_dir / client_id / f"{body['sha256']}.pdf"
    assert stored.read_bytes() == PDF


def test_same_file_twice_is_duplicate(api, client_id, settings):
    first = upload(api, client_id, PDF).json()
    r = upload(api, client_id, PDF, filename="renamed.pdf")
    assert r.status_code == 200
    assert r.json()["duplicate"] is True
    assert r.json()["id"] == first["id"]
    assert len(list((settings.upload_dir / client_id).glob("*.pdf"))) == 1


def test_same_file_other_client_is_new(api, client_id):
    other = api.post("/clients", json={"name": "Other Co"}).json()["id"]
    first = upload(api, client_id, PDF).json()
    r = upload(api, other, PDF)
    assert r.status_code == 201
    assert r.json()["id"] != first["id"]


def test_text_named_pdf_rejected(api, client_id, settings):
    r = upload(api, client_id, b"hello, not a pdf")
    assert r.status_code == 415
    assert part_files(settings) == []


def test_pdf_named_txt_accepted(api, client_id):
    r = api.post(
        f"/clients/{client_id}/documents",
        files={"file": ("notes.txt", PDF, "text/plain")},
    )
    assert r.status_code == 201


def test_empty_file(api, client_id):
    assert upload(api, client_id, b"").status_code == 400


def test_one_byte_over_limit(api, client_id, settings):
    content = PDF + b"0" * (ONE_MB - len(PDF) + 1)
    r = upload(api, client_id, content)
    assert r.status_code == 413
    assert part_files(settings) == []
    assert list((settings.upload_dir / client_id).glob("*.pdf")) == []


def test_unknown_client(api):
    assert upload(api, uuid.uuid4(), PDF).status_code == 404


def test_non_uuid_client(api):
    assert upload(api, "../etc", PDF).status_code in (404, 422)
    assert upload(api, "123", PDF).status_code == 422


def test_missing_file_field(api, client_id):
    r = api.post(f"/clients/{client_id}/documents", data={"x": "y"})
    assert r.status_code == 422


def test_path_traversal_filename(api, client_id, settings, tmp_path):
    r = upload(api, client_id, PDF, filename="../../etc/passwd.pdf")
    assert r.status_code == 201
    assert r.json()["original_filename"] == "passwd.pdf"
    # Every file written lives inside this client's folder.
    for f in tmp_path.rglob("*.pdf"):
        assert f.parent == settings.upload_dir / client_id


# --- PDF layer (step 4)


def test_damaged_pdf_rejected_and_removed(api, client_id, settings):
    r = upload(api, client_id, b"%PDF-1.4\nnot really a pdf")
    assert r.status_code == 422
    assert list(settings.upload_dir.rglob("*.pdf")) == []


def test_locked_pdf_needs_password(api, client_id):
    r = upload(api, client_id, LOCKED)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "needs_password"
    assert body["page_count"] is None
    assert body["doc_type"] == "unknown"


def test_unlock_with_right_password(api, client_id, settings):
    doc = upload(api, client_id, LOCKED).json()
    r = api.post(f"/documents/{doc['id']}/unlock", json={"password": "ABCD1234"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready"
    assert body["page_count"] == 2
    assert body["doc_type"] == "gst_invoice"
    assert (settings.upload_dir / client_id / f"{doc['sha256']}.decrypted.pdf").exists()
    assert api.get(f"/documents/{doc['id']}").json()["status"] == "ready"


def test_unlock_with_wrong_password(api, client_id, settings):
    doc = upload(api, client_id, LOCKED).json()
    r = api.post(f"/documents/{doc['id']}/unlock", json={"password": "wrong"})
    assert r.status_code == 400
    assert r.json() == {"detail": "Wrong password"}
    assert api.get(f"/documents/{doc['id']}").json()["status"] == "needs_password"
    assert list(settings.upload_dir.rglob("*.decrypted.pdf")) == []


def test_unlock_document_that_is_not_locked(api, client_id):
    doc = upload(api, client_id, PDF).json()
    r = api.post(f"/documents/{doc['id']}/unlock", json={"password": "x"})
    assert r.status_code == 409


def test_unlock_unknown_document(api):
    r = api.post(f"/documents/{uuid.uuid4()}/unlock", json={"password": "x"})
    assert r.status_code == 404


def test_unlock_empty_password(api, client_id):
    doc = upload(api, client_id, LOCKED).json()
    r = api.post(f"/documents/{doc['id']}/unlock", json={"password": ""})
    assert r.status_code == 422
