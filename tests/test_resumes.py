"""Resume upload: needs no database, so it runs against the 'Supabase down' app."""

PDF = b"%PDF-1.4\n% test resume\n"
DOCX = b"PK\x03\x04" + b"\0" * 40


def upload(c, name, data, **form):
    return c.post("/api/resumes", files={"file": (name, data, "application/octet-stream")}, data=form)


def test_upload_pdf_and_docx(down_client, settings):
    r = upload(down_client, "Jane Doe - SWE.pdf", PDF)
    assert r.status_code == 201, r.text
    assert r.json()["name"] == "Jane Doe - SWE.pdf"
    assert (settings.resumes_dir / "Jane Doe - SWE.pdf").read_bytes() == PDF
    assert upload(down_client, "cv.DOCX", DOCX).json()["name"] == "cv.docx"
    names = [x["name"] for x in down_client.get("/api/resumes").json()]
    assert {"Jane Doe - SWE.pdf", "cv.docx", "swe.pdf"} <= set(names)
    assert not [p for p in settings.resumes_dir.iterdir() if p.name.startswith(".upload-")]


def test_rejects_wrong_type_and_fake_content(down_client, settings):
    assert upload(down_client, "resume.exe", PDF).status_code == 400
    assert upload(down_client, "resume.txt", b"hello").status_code == 400
    r = upload(down_client, "resume.pdf", b"<html>not a pdf</html>")
    assert r.status_code == 400 and "valid .pdf" in r.json()["detail"]
    assert upload(down_client, "resume.docx", PDF).status_code == 400
    assert not (settings.resumes_dir / "resume.pdf").exists()


def test_rejects_too_large(down_client, settings):
    big = PDF + b"0" * (10 * 1024 * 1024)
    assert upload(down_client, "big.pdf", big).status_code == 413
    assert not (settings.resumes_dir / "big.pdf").exists()


def test_existing_file_needs_explicit_replace(down_client, settings):
    assert upload(down_client, "swe.pdf", PDF + b"new").status_code == 409
    assert (settings.resumes_dir / "swe.pdf").read_bytes() == b"%PDF-1.4 test"
    assert upload(down_client, "swe.pdf", PDF + b"new", replace="true").status_code == 201
    assert (settings.resumes_dir / "swe.pdf").read_bytes() == PDF + b"new"


def test_filename_cannot_escape_resumes_dir(down_client, settings, tmp_path):
    for evil in ("../../evil.pdf", "..\\..\\evil.pdf", "/etc/evil.pdf"):
        r = upload(down_client, evil, PDF)
        assert r.status_code in (201, 409), r.text
        assert r.json().get("name", "evil.pdf") == "evil.pdf"
    assert (settings.resumes_dir / "evil.pdf").exists()
    assert not (tmp_path / "evil.pdf").exists() and not (settings.resumes_dir.parent.parent / "evil.pdf").exists()
    r = upload(down_client, "my<script>cv?.pdf", PDF)
    assert r.json()["name"] == "my_script_cv.pdf"
    assert upload(down_client, "....pdf", PDF).status_code == 400


def test_upload_blocked_from_other_origins(down_client):
    r = down_client.post("/api/resumes", files={"file": ("x.pdf", PDF)},
                         headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
