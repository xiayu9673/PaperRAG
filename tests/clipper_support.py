"""Exercise the same pairing handshake in import tests as a real extension."""

STUDIO = "/api/settings/clipper"
EXT_ORIGIN = "chrome-extension://" + "a" * 32


def studio_action(client, action, **fields):
    return client.post(
        STUDIO, headers={"Origin": "http://testserver"}, json={"action": action, **fields}
    )


def paired_headers(client, origin=EXT_ORIGIN):
    code = studio_action(client, "issue").json()["code"]
    response = client.post("/api/clipper/pair", headers={"Origin": origin}, json={"code": code})
    assert response.status_code == 200, response.text
    return {"Origin": origin, "X-PaperRAG-Token": response.json()["token"]}
