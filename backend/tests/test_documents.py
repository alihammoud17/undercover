from backend.database import DATA, DOCUMENTS


def test_contents(client):
    contents = client.get("/api/documents").json()
    wording = [s for s in contents if s["document"] == "policy_wording"]
    manual = [s for s in contents if s["document"] == "claims_manual"]
    assert [s["number"] for s in wording] == list(range(13))
    assert [s["number"] for s in manual] == list(range(15))
    assert wording[1]["title"] == "Your plan"
    assert wording[-1]["title"] == "Definitions"
    assert manual[1]["title"] == "Purpose and scope"
    assert manual[-1]["title"] == "Records"
    assert contents[0]["document"] == "policy_wording"


def test_read_section(client):
    section = client.get("/api/documents/claims_manual/sections/9").json()
    assert section["title"] == "Repeat claims"
    assert section["text"].startswith("## 9. Repeat claims")
    assert "third claim within any 12 month period" in section["text"]


def test_read_the_introduction(client):
    section = client.get("/api/documents/policy_wording/sections/0").json()
    assert section["title"] == "Introduction"
    assert "Version 2026.1" in section["text"]


def test_unknown_sections(client):
    assert client.get("/api/documents/claims_manual/sections/99").status_code == 404
    assert client.get("/api/documents/handbook/sections/1").status_code == 404


def test_search(client):
    hits = client.get("/api/documents/search", params={"query": "wild animal"}).json()
    assert [(h["document"], h["number"]) for h in hits] == [("claims_manual", 7)]
    assert hits[0]["title"] == "Interpretation notes"
    assert hits[0]["paragraph"].startswith("**Wild animals.**")


def test_search_without_a_match(client):
    hits = client.get("/api/documents/search", params={"query": "submarine"}).json()
    assert hits == []
    assert client.get("/api/documents/search", params={"query": " "}).json() == []


def test_sections_keep_every_line(client):
    for document, name in DOCUMENTS.items():
        numbers = [
            s["number"]
            for s in client.get("/api/documents").json()
            if s["document"] == document
        ]
        joined = "\n".join(
            client.get(f"/api/documents/{document}/sections/{n}").json()["text"]
            for n in numbers
        )
        source = (DATA / name).read_text(encoding="utf-8")
        for line in source.splitlines():
            assert line.strip() in joined, line
