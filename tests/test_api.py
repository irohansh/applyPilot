def test_dashboard_renders(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "ApplyPilot" in r.text
    assert "swe.pdf" in r.text and "notes.txt" not in r.text
    for s in ("Draft", "Applied", "OA", "Interview", "Offer", "Rejected"):
        assert f'data-status="{s}"' in r.text


def test_crud_flow(client):
    r = client.post("/api/applications", json={
        "role": "SWE", "url": "https://boards.greenhouse.io/acme/jobs/42", "resume": "swe.pdf"})
    assert r.status_code == 201, r.text
    app = r.json()
    assert (app["company"], app["job_id"]) == ("acme", "42")  # filled from the link

    r = client.patch(f"/api/applications/{app['id']}", json={"status": "Applied", "company": "Acme Inc"})
    assert r.json()["status"] == "Applied" and r.json()["applied_on"]

    assert [a["id"] for a in client.get("/api/applications", params={"q": "acme"}).json()] == [app["id"]]
    assert client.get("/api/applications", params={"status": "Offer"}).json() == []
    assert client.get("/api/applications", params={"status": "Bogus"}).status_code == 400

    assert client.delete(f"/api/applications/{app['id']}").status_code == 204
    assert client.get(f"/api/applications/{app['id']}").status_code == 404


def test_duplicate_warning_and_force(client):
    body = {"company": "Acme", "role": "SWE", "url": "https://jobs.lever.co/acme/abc"}
    assert client.post("/api/applications", json=body).status_code == 201
    r = client.post("/api/applications", json={**body, "url": body["url"] + "?lever-source=li"})
    assert r.status_code == 409
    assert r.json()["duplicates"][0]["match"] == "same link"
    assert client.post("/api/applications", json={**body, "force": True}).status_code == 201


def test_validation(client):
    assert client.post("/api/applications", json={"status": "Ghosted"}).status_code == 422
    assert client.patch("/api/applications/1", json={"status": "Applied"}).status_code == 404


def test_run_check(client):
    client.post("/api/applications", json={"company": "acme", "job_id": "42", "role": "SWE"})
    r = client.post("/api/run/check", json={
        "url": "https://boards.greenhouse.io/acme/jobs/42", "resume": "swe.pdf"})
    assert r.status_code == 200
    assert r.json()["job"]["ats"] == "greenhouse"
    assert r.json()["duplicates"][0]["match"] == "same company and job ID"
    # resume must be a real file in resumes/ (no path tricks)
    assert client.post("/api/run/check", json={"url": "https://x.com", "resume": "../.env"}).status_code == 400
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "data:text/html,x"):
        assert client.post("/api/run/check", json={"url": bad, "resume": "swe.pdf"}).status_code == 422
        assert client.post("/api/applications", json={"url": bad}).status_code == 422


def test_run_status_idle(client):
    r = client.get("/api/run").json()
    assert r["phase"] == "idle" and r["events"] == []


def test_local_only_guard(client):
    assert client.get("/", headers={"host": "evil.example"}).status_code == 403
    r = client.post("/api/applications", json={"company": "X"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/applications", json={"company": "X"}, headers={"origin": "http://127.0.0.1:8765"})
    assert r.status_code == 201
