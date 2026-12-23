"""CRUD lifecycle matrix: one parametrized scenario set per writable entity.

Every write is followed by a read of the same entity, so the oracle is the stored state and not
the write response. Each entity is described by a small adapter (how to create, read, update and
delete it through the API); the test functions below are shared by all of them.

Steps that do not apply to an entity are left out of its parametrization on purpose, with the
reason next to the adapter:

* ``weight``, ``assistant memory``: POST is an upsert, so "update" is a second POST and
  "update a missing id" does not exist (it would create).
* ``assistant history``: only "clear everything" exists, there is no per-message id.
* ``profile`` (``/auth/me``) and ``feedback``: no create/delete (profile) or no update/delete
  (feedback) endpoints.
* catalog (``muscles``, ``exercises``): writes are root-only, so the "other user" is a non-root
  user and gets 403 instead of 404, and reading the catalog is not private.

Conventions pinned here: a resource that belongs to another user answers **404** (workouts,
weight, memory); exercise requests answer **403** ("Not your request"); root-only writes answer
**403** to a regular user; no token or a bad token answers **401**.
"""

import pytest

MISSING_ID = "00000000-0000-0000-0000-000000000000"
BAD_TOKEN = {"Authorization": "Bearer not-a-valid-token"}
NO_TOKEN: dict = {}


class World:
    """What every adapter needs: the client and the three identities plus a seeded catalog."""

    def __init__(self, client, user, user_b, root, muscle, exercise):
        self.client = client
        self.user = user
        self.user_b = user_b
        self.root = root
        self.muscle = muscle
        self.exercise = exercise


@pytest.fixture
def world(client, auth_headers, user_b_headers, root_headers, sample_muscle, sample_exercise):
    return World(client, auth_headers, user_b_headers, root_headers, sample_muscle, sample_exercise)


class Entity:
    """Adapter for one entity. Subclasses fill in the API calls; ``None`` means "does not apply"."""

    name = ""
    # Who owns the data, who plays "somebody else", and who is allowed to read it back.
    owner = "user"
    stranger = "user_b"
    reader = None  # defaults to the owner
    # What the stranger gets on write: 404 hides the resource, 403 refuses it, 200/201/204 means
    # the call is allowed but only touches the stranger's own data.
    stranger_write_status = 404
    stranger_delete_status = None  # defaults to stranger_write_status
    # "hidden": the stranger does not see it; "public": everyone sees it; "forbidden": 403.
    stranger_read = "hidden"
    # Status of delete (success) and of deleting again.
    delete_status = 204
    delete_again_status = 404
    incomplete_status = 422

    def headers(self, w, who):
        return getattr(w, who)

    # --- API calls: each returns the raw response -------------------------------------------
    async def create(self, w, headers):
        raise NotImplementedError

    def entity_id(self, w, response):
        return response.json()["id"]

    async def read(self, w, headers, entity_id):
        raise NotImplementedError

    def find(self, response, entity_id):
        """Pull this entity out of the read response, or ``None`` when it is not there."""
        if response.status_code != 200:
            return None
        return response.json()

    async def update(self, w, headers, entity_id):
        return None

    async def delete(self, w, headers, entity_id):
        return None

    async def incomplete(self, w, headers):
        return None

    def assert_created(self, item):
        raise NotImplementedError

    def assert_updated(self, item):
        raise NotImplementedError

    def assert_unchanged_by_stranger(self, item):
        self.assert_created(item)


class ListEntity(Entity):
    """Entities that are read back from a collection endpoint and found by id."""

    def find(self, response, entity_id):
        if response.status_code != 200:
            return None
        return next((row for row in response.json() if row.get("id") == entity_id), None)


class Workout(Entity):
    name = "workouts"

    def _body(self, w, title, value):
        return {
            "start_time": "2026-05-01T10:00:00",
            "end_time": "2026-05-01T11:00:00",
            "title": title,
            "exercise_sets": [{"exercise_id": w.exercise.id, "value": value, "measurement": "kg"}],
        }

    async def create(self, w, headers):
        return await w.client.post("/workouts", headers=headers, json=self._body(w, "Push day", "40"))

    async def read(self, w, headers, entity_id):
        return await w.client.get(f"/workouts/{entity_id}", headers=headers)

    async def update(self, w, headers, entity_id):
        return await w.client.put(
            f"/workouts/{entity_id}", headers=headers, json=self._body(w, "Pull day", "55")
        )

    async def delete(self, w, headers, entity_id):
        return await w.client.delete(f"/workouts/{entity_id}", headers=headers)

    async def incomplete(self, w, headers):
        return await w.client.post("/workouts", headers=headers, json={"title": "no times"})

    delete_status = 200

    def assert_created(self, item):
        assert item["title"] == "Push day"
        assert [s["value"] for s in item["exercise_sets"]] == ["40"]

    def assert_updated(self, item):
        assert item["title"] == "Pull day"
        assert [s["value"] for s in item["exercise_sets"]] == ["55"]


class Muscle(ListEntity):
    name = "muscles"
    owner = "root"
    stranger = "user"
    stranger_write_status = 403
    stranger_read = "public"  # GET /muscles is a public catalog
    delete_status = 200

    async def create(self, w, headers):
        return await w.client.post("/muscles", headers=headers, json={"name": "espalda"})

    async def read(self, w, headers, entity_id):
        return await w.client.get("/muscles", headers=headers)

    async def update(self, w, headers, entity_id):
        return await w.client.put(f"/muscles/{entity_id}", headers=headers, json={"name": "dorsal"})

    async def delete(self, w, headers, entity_id):
        return await w.client.delete(f"/muscles/{entity_id}", headers=headers)

    async def incomplete(self, w, headers):
        return await w.client.post("/muscles", headers=headers, json={})

    def assert_created(self, item):
        assert item["name"] == "espalda"

    def assert_updated(self, item):
        assert item["name"] == "dorsal"


class Exercise(ListEntity):
    name = "exercises"
    owner = "root"
    stranger = "user"
    stranger_write_status = 403
    stranger_read = "public"  # any authenticated user reads the catalog
    delete_status = 200

    async def create(self, w, headers):
        return await w.client.post(
            "/exercises", headers=headers, json={"name": "remo", "muscle_id": w.muscle.id}
        )

    async def read(self, w, headers, entity_id):
        return await w.client.get("/exercises", headers=headers)

    async def update(self, w, headers, entity_id):
        return await w.client.put(
            f"/exercises/{entity_id}", headers=headers, json={"name": "remo con barra"}
        )

    async def delete(self, w, headers, entity_id):
        return await w.client.delete(f"/exercises/{entity_id}", headers=headers)

    async def incomplete(self, w, headers):
        return await w.client.post("/exercises", headers=headers, json={"name": "no muscle"})

    def assert_created(self, item):
        assert item["name"] == "remo"
        assert item["muscle"]["id"]

    def assert_updated(self, item):
        assert item["name"] == "remo con barra"


class ExerciseRequest(ListEntity):
    name = "exercise-requests"
    stranger_write_status = 403  # the router answers "Not your request", not 404

    async def create(self, w, headers):
        return await w.client.post(
            "/exercise-requests",
            headers=headers,
            json={"type": "exercise", "exercise_name": "face pull", "muscle_id": w.muscle.id},
        )

    async def read(self, w, headers, entity_id):
        return await w.client.get("/exercise-requests/my", headers=headers)

    async def update(self, w, headers, entity_id):
        return await w.client.put(
            f"/exercise-requests/{entity_id}", headers=headers, json={"exercise_name": "face pull cable"}
        )

    async def delete(self, w, headers, entity_id):
        return await w.client.delete(f"/exercise-requests/{entity_id}", headers=headers)

    async def incomplete(self, w, headers):
        return await w.client.post("/exercise-requests", headers=headers, json={})

    def assert_created(self, item):
        assert item["exercise_name"] == "face pull"
        assert item["status"] == "pending"

    def assert_updated(self, item):
        assert item["exercise_name"] == "face pull cable"


class Weight(ListEntity):
    name = "weight"
    day = "2026-05-01"
    # POST /weight/ upserts by date, so "update" is a second POST for the same date. A stranger
    # posting that date creates their own entry (201) and cannot touch this one.
    stranger_write_status = 201
    stranger_delete_status = 404

    async def create(self, w, headers):
        return await w.client.post(
            "/weight/", headers=headers, json={"date": self.day, "weight_kg": 80.0}
        )

    async def read(self, w, headers, entity_id):
        return await w.client.get("/weight/", headers=headers, params={"date": self.day})

    async def update(self, w, headers, entity_id):
        return await w.client.post(
            "/weight/", headers=headers, json={"date": self.day, "weight_kg": 78.5}
        )

    async def delete(self, w, headers, entity_id):
        return await w.client.delete(f"/weight/{entity_id}", headers=headers)

    async def incomplete(self, w, headers):
        return await w.client.post("/weight/", headers=headers, json={"date": self.day})

    def assert_created(self, item):
        assert item["weight_kg"] == 80.0

    def assert_updated(self, item):
        assert item["weight_kg"] == 78.5


class Memory(ListEntity):
    name = "assistant memory"
    # POST /assistant/memory upserts by key: "update" is a second POST with the same key.
    stranger_write_status = 200
    stranger_delete_status = 404

    async def create(self, w, headers):
        return await w.client.post(
            "/assistant/memory", headers=headers, json={"key": "objetivo", "value": "ganar masa"}
        )

    async def read(self, w, headers, entity_id):
        return await w.client.get("/assistant/memory", headers=headers)

    async def update(self, w, headers, entity_id):
        return await w.client.post(
            "/assistant/memory", headers=headers, json={"key": "objetivo", "value": "definir"}
        )

    async def delete(self, w, headers, entity_id):
        return await w.client.delete(f"/assistant/memory/{entity_id}", headers=headers)

    async def incomplete(self, w, headers):
        return await w.client.post("/assistant/memory", headers=headers, json={"key": "sin valor"})

    def assert_created(self, item):
        assert item["value"] == "ganar masa"

    def assert_updated(self, item):
        assert item["value"] == "definir"


class History(Entity):
    name = "assistant history"
    # The only deletion is "clear the whole chat" and it is idempotent: 204 every time. A
    # message has no id, so the content stands in for it.
    delete_again_status = 204
    stranger_write_status = 204  # a stranger clears only their own chat

    async def create(self, w, headers):
        return await w.client.post(
            "/assistant/history", headers=headers, json={"role": "user", "content": "hola coach"}
        )

    def entity_id(self, w, response):
        return "hola coach"

    async def read(self, w, headers, entity_id):
        return await w.client.get("/assistant/history", headers=headers)

    def find(self, response, entity_id):
        if response.status_code != 200:
            return None
        return next((m for m in response.json() if m["content"] == entity_id), None)

    async def delete(self, w, headers, entity_id):
        return await w.client.delete("/assistant/history", headers=headers)

    async def incomplete(self, w, headers):
        return await w.client.post("/assistant/history", headers=headers, json={"role": "user"})

    def assert_created(self, item):
        assert item == {"role": "user", "content": "hola coach"}


class Profile(Entity):
    name = "profile"
    # There is no create/delete: the profile exists with the account. "Update" is PUT /auth/me
    # and the identity comes from the token, so there is no id to guess.
    stranger_write_status = 200  # a stranger edits their own profile only

    async def read(self, w, headers, entity_id):
        return await w.client.get("/auth/me", headers=headers)

    async def update(self, w, headers, entity_id):
        return await w.client.put("/auth/me", headers=headers, json={"height_cm": 181.5})

    async def incomplete(self, w, headers):
        return await w.client.put("/auth/me", headers=headers, json={"height_cm": 5})

    def assert_created(self, item):
        assert item["height_cm"] is None

    def assert_updated(self, item):
        assert item["height_cm"] == 181.5


class Feedback(Entity):
    name = "feedback"
    # Write-only for users, readable by root only; there is no update or delete endpoint.
    reader = "root"
    stranger = "user"
    stranger_read = "forbidden"

    async def create(self, w, headers):
        return await w.client.post(
            "/feedback/", headers=headers, json={"message": "Great app, thanks", "rating": 5}
        )

    def entity_id(self, w, response):
        return "Great app, thanks"

    async def read(self, w, headers, entity_id):
        return await w.client.get("/feedback/", headers=headers)

    def find(self, response, entity_id):
        if response.status_code != 200:
            return None
        return next((f for f in response.json() if f["message"] == entity_id), None)

    async def incomplete(self, w, headers):
        return await w.client.post("/feedback/", headers=headers, json={"message": "hi"})

    def assert_created(self, item):
        assert item["rating"] == 5
        assert item["user_email"] == "user@test.com"


ENTITIES = [Workout(), Muscle(), Exercise(), ExerciseRequest(), Weight(), Memory(), History(), Profile(), Feedback()]

CREATABLE = [e for e in ENTITIES if not isinstance(e, Profile)]
UPDATABLE = [e for e in ENTITIES if not isinstance(e, (History, Feedback))]
# Upserts and the profile have no "update a missing id": there is no id, or the call creates.
UPDATE_MISSING = [e for e in UPDATABLE if not isinstance(e, (Weight, Memory, Profile))]
DELETABLE = [e for e in ENTITIES if not isinstance(e, (Profile, Feedback))]
# History has no id: "delete a missing one" is just clearing an empty chat (covered by delete twice).
DELETE_MISSING = [e for e in DELETABLE if not isinstance(e, History)]
# The profile has no id and no create step: the token is the identity, so there is nothing to peek at.
PRIVATE_ID_ENTITIES = [e for e in CREATABLE if e.stranger_read != "public"]


def ids(entities):
    return [e.name for e in entities]


def headers_of(entity, w, who=None):
    return getattr(w, who or entity.owner)


async def create_and_read(entity, w):
    owner = headers_of(entity, w)
    response = await entity.create(w, owner)
    assert response.status_code in (200, 201), response.text
    entity_id = entity.entity_id(w, response)
    item = entity.find(await entity.read(w, headers_of(entity, w, entity.reader or entity.owner), entity_id), entity_id)
    return entity_id, item


@pytest.mark.anyio
@pytest.mark.parametrize("entity", CREATABLE, ids=ids(CREATABLE))
async def test_create_then_read_back(entity, world):
    entity_id, item = await create_and_read(entity, world)
    assert item is not None, "the created entity is not returned by its read endpoint"
    entity.assert_created(item)


@pytest.mark.anyio
async def test_profile_starts_without_height(world):
    entity = Profile()
    item = entity.find(await entity.read(world, world.user, None), None)
    entity.assert_created(item)


@pytest.mark.anyio
@pytest.mark.parametrize("entity", UPDATABLE, ids=ids(UPDATABLE))
async def test_update_then_read_back(entity, world):
    entity_id = None
    if not isinstance(entity, Profile):
        entity_id, _ = await create_and_read(entity, world)
    owner = headers_of(entity, world)
    response = await entity.update(world, owner, entity_id)
    assert response.status_code in (200, 201), response.text
    reader = headers_of(entity, world, entity.reader or entity.owner)
    item = entity.find(await entity.read(world, reader, entity_id), entity_id)
    assert item is not None
    entity.assert_updated(item)


@pytest.mark.anyio
@pytest.mark.parametrize("entity", DELETABLE, ids=ids(DELETABLE))
async def test_delete_then_read_is_gone(entity, world):
    entity_id, _ = await create_and_read(entity, world)
    response = await entity.delete(world, headers_of(entity, world), entity_id)
    assert response.status_code == entity.delete_status, response.text
    read = await entity.read(world, headers_of(entity, world), entity_id)
    # Single-resource reads answer 404; collection reads must simply no longer list it.
    if isinstance(entity, Workout):
        assert read.status_code == 404
    else:
        assert entity.find(read, entity_id) is None


@pytest.mark.anyio
@pytest.mark.parametrize("entity", DELETABLE, ids=ids(DELETABLE))
async def test_delete_twice(entity, world):
    entity_id, _ = await create_and_read(entity, world)
    owner = headers_of(entity, world)
    first = await entity.delete(world, owner, entity_id)
    assert first.status_code == entity.delete_status
    second = await entity.delete(world, owner, entity_id)
    assert second.status_code == entity.delete_again_status, second.text


@pytest.mark.anyio
@pytest.mark.parametrize("entity", DELETE_MISSING, ids=ids(DELETE_MISSING))
async def test_delete_missing_is_404(entity, world):
    response = await entity.delete(world, headers_of(entity, world), MISSING_ID)
    assert response.status_code == 404


@pytest.mark.anyio
@pytest.mark.parametrize("entity", UPDATE_MISSING, ids=ids(UPDATE_MISSING))
async def test_update_missing_is_404(entity, world):
    response = await entity.update(world, headers_of(entity, world), MISSING_ID)
    assert response.status_code == 404


@pytest.mark.anyio
@pytest.mark.parametrize("entity", CREATABLE + [Profile()], ids=ids(CREATABLE + [Profile()]))
async def test_incomplete_data_is_422(entity, world):
    response = await entity.incomplete(world, headers_of(entity, world))
    assert response.status_code == entity.incomplete_status, response.text


@pytest.mark.anyio
@pytest.mark.parametrize("entity", PRIVATE_ID_ENTITIES, ids=ids(PRIVATE_ID_ENTITIES))
async def test_stranger_cannot_read(entity, world):
    entity_id, _ = await create_and_read(entity, world)
    read = await entity.read(world, headers_of(entity, world, entity.stranger), entity_id)
    if entity.stranger_read == "forbidden":
        assert read.status_code == 403
    else:
        assert entity.find(read, entity_id) is None
        if isinstance(entity, Workout):
            assert read.status_code == 404


@pytest.mark.anyio
@pytest.mark.parametrize("entity", [e for e in ENTITIES if e.stranger_read == "public"], ids=lambda e: e.name)
async def test_catalog_is_readable_by_everyone(entity, world):
    entity_id, item = await create_and_read(entity, world)
    read = await entity.read(world, headers_of(entity, world, entity.stranger), entity_id)
    assert entity.find(read, entity_id) is not None


@pytest.mark.anyio
@pytest.mark.parametrize("entity", UPDATABLE, ids=ids(UPDATABLE))
async def test_stranger_update_leaves_owner_data_unchanged(entity, world):
    entity_id = None
    if not isinstance(entity, Profile):
        entity_id, _ = await create_and_read(entity, world)
    response = await entity.update(world, headers_of(entity, world, entity.stranger), entity_id)
    assert response.status_code == entity.stranger_write_status, response.text
    reader = headers_of(entity, world, entity.reader or entity.owner)
    item = entity.find(await entity.read(world, reader, entity_id), entity_id)
    assert item is not None
    entity.assert_unchanged_by_stranger(item)


@pytest.mark.anyio
@pytest.mark.parametrize("entity", DELETABLE, ids=ids(DELETABLE))
async def test_stranger_delete_leaves_owner_data(entity, world):
    entity_id, _ = await create_and_read(entity, world)
    response = await entity.delete(world, headers_of(entity, world, entity.stranger), entity_id)
    assert response.status_code == (entity.stranger_delete_status or entity.stranger_write_status), response.text
    reader = headers_of(entity, world, entity.reader or entity.owner)
    item = entity.find(await entity.read(world, reader, entity_id), entity_id)
    assert item is not None
    entity.assert_created(item)


def _implements(entity, operation):
    return getattr(type(entity), operation) is not getattr(Entity, operation)


# (entity, operation) pairs that exist. GET /muscles is public by design, so it is left out.
AUTH_CASES = [
    (e, op)
    for e in ENTITIES
    for op in ("create", "read", "update", "delete")
    if _implements(e, op) and not (isinstance(e, Muscle) and op == "read")
]


@pytest.mark.anyio
@pytest.mark.parametrize("token", [NO_TOKEN, BAD_TOKEN], ids=["no-token", "invalid-token"])
@pytest.mark.parametrize("entity,operation", AUTH_CASES, ids=[f"{e.name}-{op}" for e, op in AUTH_CASES])
async def test_unauthenticated_calls_get_401(entity, operation, token, world):
    call = getattr(entity, operation)
    args = (world, token) if operation == "create" else (world, token, MISSING_ID)
    response = await call(*args)
    assert response.status_code == 401, response.text


# --- Known bugs found by the lifecycle probes -------------------------------------------------
# Each test states the behavior the API should have and is ``xfail(strict=True)``: it fails today,
# and will turn into an error (XPASS) the moment the bug is fixed, which is the cue to drop the
# marker. Not fixed in this PR on purpose; see docs/test-audit.md.


@pytest.mark.anyio
async def test_weight_rejects_a_malformed_date(client, auth_headers):
    response = await client.post("/weight/", headers=auth_headers, json={"date": "not-a-date", "weight_kg": 70})
    assert response.status_code == 422


@pytest.mark.anyio
async def test_exercise_request_update_rejects_unknown_muscle(client, auth_headers, sample_muscle):
    created = await client.post(
        "/exercise-requests",
        headers=auth_headers,
        json={"type": "exercise", "exercise_name": "face pull", "muscle_id": sample_muscle.id},
    )
    request_id = created.json()["id"]
    response = await client.put(
        f"/exercise-requests/{request_id}", headers=auth_headers, json={"muscle_id": "nope"}
    )
    assert response.status_code == 404
    mine = (await client.get("/exercise-requests/my", headers=auth_headers)).json()
    assert [r["muscle_id"] for r in mine if r["id"] == request_id] == [sample_muscle.id]


@pytest.mark.anyio
async def test_exercise_request_update_rejects_empty_name(client, auth_headers, sample_muscle):
    created = await client.post(
        "/exercise-requests",
        headers=auth_headers,
        json={"type": "exercise", "exercise_name": "face pull", "muscle_id": sample_muscle.id},
    )
    response = await client.put(
        f"/exercise-requests/{created.json()['id']}", headers=auth_headers, json={"exercise_name": ""}
    )
    assert response.status_code == 422


@pytest.mark.anyio
async def test_exercise_request_create_rejects_blank_name(client, auth_headers, sample_muscle):
    response = await client.post(
        "/exercise-requests",
        headers=auth_headers,
        json={"type": "exercise", "exercise_name": "   ", "muscle_id": sample_muscle.id},
    )
    assert response.status_code == 422
    assert (await client.get("/exercise-requests/my", headers=auth_headers)).json() == []


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["", "\t\n"])
async def test_exercise_request_create_rejects_empty_names(client, auth_headers, sample_muscle, name):
    response = await client.post(
        "/exercise-requests",
        headers=auth_headers,
        json={"type": "exercise", "exercise_name": name, "muscle_id": sample_muscle.id},
    )
    assert response.status_code == 422


@pytest.mark.anyio
async def test_exercise_request_create_trims_the_name(client, auth_headers, sample_muscle):
    response = await client.post(
        "/exercise-requests",
        headers=auth_headers,
        json={"type": "exercise", "exercise_name": "  face pull  ", "muscle_id": sample_muscle.id},
    )
    assert response.status_code == 201
    assert response.json()["exercise_name"] == "face pull"


@pytest.mark.anyio
@pytest.mark.xfail(strict=True, reason="POST /feedback/ has no maximum length (100 000 characters accepted)")
async def test_feedback_message_has_a_length_limit(client, auth_headers):
    response = await client.post("/feedback/", headers=auth_headers, json={"message": "x" * 100_000})
    assert response.status_code == 422


@pytest.mark.anyio
async def test_exercise_request_admin_edit_rejects_unknown_muscle(client, auth_headers, root_headers, sample_muscle):
    created = await client.post(
        "/exercise-requests",
        headers=auth_headers,
        json={"type": "exercise", "exercise_name": "face pull", "muscle_id": sample_muscle.id},
    )
    request_id = created.json()["id"]
    response = await client.put(
        f"/exercise-requests/{request_id}/admin-edit", headers=root_headers, json={"muscle_id": "nope"}
    )
    assert response.status_code == 404
    mine = (await client.get("/exercise-requests/my", headers=auth_headers)).json()
    assert [r["muscle_id"] for r in mine if r["id"] == request_id] == [sample_muscle.id]
