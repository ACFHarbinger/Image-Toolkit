"""Tests for the unified DAL (middleware/src/database/unified/) — DB.3.

Engine-level tests over a tmp SQLCipher database; no GUI, no JVM.
"""

from pathlib import Path

import pytest

backend = pytest.importorskip("backend")

from middleware.src.database.unified import session  # noqa: E402
from middleware.src.database.unified.entity_repo import EntityRepo  # noqa: E402
from middleware.src.database.unified.image_repo import ImageRepo  # noqa: E402
from middleware.src.database.unified.manager import Management  # noqa: E402
from middleware.src.database.unified.media_repo import MediaRepo  # noqa: E402
from middleware.src.database.unified.search_repo import SearchRepo  # noqa: E402
from middleware.src.database.unified.tag_repo import TagRepo  # noqa: E402


@pytest.fixture()
def db(tmp_path):
    handle = backend.database.Database(str(tmp_path / "lib.db"), "pw", "salt")
    session.ensure_schema(handle)
    yield handle
    handle.close()


# ---------------------------------------------------------------------------
# session
# ---------------------------------------------------------------------------


def test_session_lifecycle(tmp_path):
    session.close_session()  # ensure clean slate
    db = session.open_session("pw", "salt", db_path=str(tmp_path / "s.db"))
    assert session.is_open()
    assert session.get_session() is db
    # Idempotent for the same path
    assert session.open_session("pw", "salt", db_path=str(tmp_path / "s.db")) is db
    # Different path refused while open
    with pytest.raises(RuntimeError, match="already open"):
        session.open_session("pw", "salt", db_path=str(tmp_path / "other.db"))
    assert db.schema_version() == session.SCHEMA_VERSION
    session.close_session()
    assert not session.is_open()
    with pytest.raises(RuntimeError, match="not open"):
        session.get_session()


def test_ensure_schema_idempotent(db):
    session.ensure_schema(db)  # second application must not raise
    assert db.schema_version() == session.SCHEMA_VERSION
    assert session.fts_enabled(db) == db.has_fts5()


# ---------------------------------------------------------------------------
# media / entity round trips
# ---------------------------------------------------------------------------

LEGACY_ENTRY = {
    "id": "m-1",
    "title": "Cowboy Bebop",
    "type": "Anime",
    "status": "Completed",
    "personal_rating": 9,
    "community_rating": 8.8,
    "year": 1998,
    "episodes": 26,
    "current_episode": 26,
    "genres": "Sci-Fi, Action",
    "tags": "space, bounty hunter",
    "creator": "Sunrise",
    "associated_entities": [],
    "local_file": "/media/bebop/ep01.mkv",
    "web_link": "https://example.org/bebop",
    "review": "classic",
    "image_path": "/imgs/bebop.jpg",
    "episode_list": [
        {"id": "ep-1", "number": 1, "title": "Asteroid Blues",
         "date_watched": "2026-01-01", "rating": 9, "review": "",
         "image_path": "", "local_file": "/media/bebop/ep01.mkv",
         "web_link": ""},
        {"id": "ep-2", "number": 2, "title": "Stray Dog Strut",
         "date_watched": "", "rating": 0, "review": "",
         "image_path": "", "local_file": "", "web_link": ""},
    ],
    "date_added": "2026-07-01",
    "date_watched": "2026-07-02",
    "mal_id": 1,  # legacy ad-hoc key -> must survive via extra
}

LEGACY_ENTITY = {
    "id": "ent-abc12345",
    "name": "Shinichiro Watanabe",
    "first_name": "Shinichiro",
    "last_name": "Watanabe",
    "type": "Person",
    "role": "Director",
    "rating": 10,
    "year": 1965,
    "image_path": "/imgs/watanabe.jpg",
    "notes": "director",
    "credit_list": [
        {"id": "cr-1", "title": "Cowboy Bebop", "role": "Director",
         "year": 1998, "rating": 10, "notes": "", "image_path": ""},
    ],
    "associated_content": [],
    "associated_entities": [],
    "date_added": "2026-07-01",
}


def test_media_round_trip(db):
    repo = MediaRepo(db)
    repo.save_media(LEGACY_ENTRY)
    out = repo.get_media("m-1")

    assert out is not None
    for key in ("title", "type", "status", "year", "creator", "review",
                "web_link", "local_file", "image_path", "date_added",
                "date_watched", "episodes", "current_episode"):
        assert out[key] == LEGACY_ENTRY[key], key
    assert out["mal_id"] == 1                       # extra survived
    assert set(out["genres"].split(", ")) == {"Sci-Fi", "Action"}
    assert set(out["tags"].split(", ")) == {"space", "bounty hunter"}
    eps = out["episode_list"]
    assert [e["id"] for e in eps] == ["ep-1", "ep-2"]
    assert eps[0]["title"] == "Asteroid Blues"

    # Update replaces relations, not duplicates them
    entry2 = dict(LEGACY_ENTRY, genres="Sci-Fi", episode_list=[])
    repo.save_media(entry2)
    out = repo.get_media("m-1")
    assert out["genres"] == "Sci-Fi"
    assert out["episode_list"] == []
    assert repo.count() == 1


def test_integral_ratings_round_trip_as_ints(db):
    """REAL columns must not leak floats back for integral legacy values —
    the card widgets do '"★" * rating' (S210 startup crash regression)."""
    media = MediaRepo(db)
    media.save_media(dict(LEGACY_ENTRY))
    out = media.get_media("m-1")
    assert out["personal_rating"] == 9 and isinstance(out["personal_rating"], int)
    assert isinstance(out["episode_list"][0]["rating"], int)
    # Genuinely fractional values stay floats.
    assert out["community_rating"] == 8.8 and isinstance(out["community_rating"], float)

    entities = EntityRepo(db)
    entities.save_entity(dict(LEGACY_ENTITY))
    ent = entities.get_entity("ent-abc12345")
    assert ent["rating"] == 10 and isinstance(ent["rating"], int)
    assert isinstance(ent["credit_list"][0]["rating"], int)


def test_entity_round_trip_and_associations(db):
    media = MediaRepo(db)
    entities = EntityRepo(db)

    media.save_media(dict(LEGACY_ENTRY))
    ent = dict(LEGACY_ENTITY, associated_content=["m-1"])
    entities.save_entity(ent)

    out = entities.get_entity("ent-abc12345")
    assert out["name"] == "Shinichiro Watanabe"
    assert out["credit_list"][0]["title"] == "Cowboy Bebop"
    assert out["credit_list"][0]["notes"] == ""
    assert out["associated_content"] == ["m-1"]

    # The SAME table serves the media side — no sync loops needed.
    assert media.get_media("m-1")["associated_entities"] == ["ent-abc12345"]

    # Removing the link from the media side is visible from the entity side.
    media.set_entity_links("m-1", [])
    assert entities.get_entity("ent-abc12345")["associated_content"] == []


def test_media_group_links(db):
    """DB.8a: media_groups M2M -- link a media entry to an image group."""
    media = MediaRepo(db)
    images = ImageRepo(db)
    media.save_media(dict(LEGACY_ENTRY))
    gid = images.add_group("Cowboy Bebop Scans")

    assert media.get_linked_groups("m-1") == []
    media.link_group("m-1", gid)
    assert media.get_linked_groups("m-1") == [{"id": gid, "name": "Cowboy Bebop Scans"}]
    assert media.get_media_for_group(gid) == [
        {"id": "m-1", "title": LEGACY_ENTRY["title"]}
    ]

    # Linking twice is idempotent (INSERT OR IGNORE).
    media.link_group("m-1", gid)
    assert len(media.get_linked_groups("m-1")) == 1

    media.unlink_group("m-1", gid)
    assert media.get_linked_groups("m-1") == []


def test_media_group_fuzzy_suggestions(db):
    """DB.8a: title<->group-name auto-suggest for the "link groups" UI."""
    media = MediaRepo(db)
    names = ["Cowboy Bebop", "Trigun", "Cowboy Bebop Scans (RAW)"]

    # Most-specific (longest) match first.
    assert media.suggest_group_matches("Cowboy Bebop", names) == [
        "Cowboy Bebop Scans (RAW)", "Cowboy Bebop",
    ]
    assert media.suggest_group_matches("trigun", names) == ["Trigun"]  # case-insensitive
    assert media.suggest_group_matches("no match here", names) == []
    assert media.suggest_group_matches("", names) == []


def test_entity_image_links(db, tmp_path):
    """DB.8b: entity_images M2M -- link an entity to a library image."""
    entities = EntityRepo(db)
    images = ImageRepo(db)
    entities.save_entity(dict(LEGACY_ENTITY))
    p = tmp_path / "person.png"
    p.write_bytes(b"x")
    image_id = images.add_image(str(p), tags=[])

    assert entities.get_linked_images("ent-abc12345") == []
    entities.link_image("ent-abc12345", image_id)
    assert entities.get_linked_images("ent-abc12345") == [
        {"id": image_id, "file_path": str(p.absolute())}
    ]
    assert entities.get_entities_for_image(image_id) == [
        {"id": "ent-abc12345", "name": "Shinichiro Watanabe"}
    ]

    entities.unlink_image("ent-abc12345", image_id)
    assert entities.get_linked_images("ent-abc12345") == []
    assert entities.get_entities_for_image(image_id) == []


def test_peer_links_undirected(db):
    entities = EntityRepo(db)
    entities.save_entity({"id": "ent-b", "name": "B"})
    entities.save_entity({"id": "ent-a", "name": "A", "associated_entities": ["ent-b"]})

    # Visible from both sides regardless of insertion direction.
    assert entities.get_entity("ent-a")["associated_entities"] == ["ent-b"]
    assert entities.get_entity("ent-b")["associated_entities"] == ["ent-a"]

    # Self and unknown peers are skipped, not errors.
    entities.set_peer_links("ent-a", ["ent-a", "ent-missing"])
    assert entities.get_entity("ent-a")["associated_entities"] == []


def test_delete_cascades(db):
    media = MediaRepo(db)
    entities = EntityRepo(db)
    media.save_media(dict(LEGACY_ENTRY))
    entities.save_entity(dict(LEGACY_ENTITY, associated_content=["m-1"]))

    assert media.delete_media("m-1")
    assert db.query("SELECT count(*) FROM episodes", ()) == [(0,)]
    assert db.query("SELECT count(*) FROM media_entity", ()) == [(0,)]
    assert db.query("SELECT count(*) FROM media_tags", ()) == [(0,)]
    # Entity untouched
    assert entities.get_entity("ent-abc12345") is not None

    assert entities.delete_entity("ent-abc12345")
    assert db.query("SELECT count(*) FROM credits", ()) == [(0,)]


# ---------------------------------------------------------------------------
# image repo
# ---------------------------------------------------------------------------


def test_image_add_update_and_groups(db, tmp_path):
    repo = ImageRepo(db)
    img = tmp_path / "photo.png"
    img.write_bytes(b"png-bytes")

    image_id = repo.add_image(
        str(img), group_name="Trips", subgroup_name="Beach",
        tags=["sunset", "sea"], width=800, height=600,
    )
    out = repo.get_image_by_path(str(img))
    assert out["id"] == image_id
    assert out["group_name"] == "Trips"
    assert out["subgroup_name"] == "Beach"
    assert out["tags"] == ["sea", "sunset"]
    assert out["file_size"] == len(b"png-bytes")

    # Upsert by path: same id, updated fields
    again = repo.add_image(str(img), tags=["sunset"])
    assert again == image_id
    assert repo.get_image_tags(image_id) == ["sunset"]
    assert repo.count() == 1

    # update_image: None leaves, values replace
    repo.update_image(image_id, subgroup_name="", tags=[])
    out = repo.get_image_by_path(str(img))
    assert out["subgroup_name"] is None
    assert out["group_name"] == "Trips"
    assert out["tags"] == []

    # groups API parity
    assert repo.get_all_groups() == ["Trips"]
    assert repo.get_subgroups_for_group("Trips") == ["Beach"]
    assert repo.get_all_subgroups_detailed() == [("Beach", "Trips")]
    repo.rename_group("Trips", "Voyages")
    assert repo.get_all_groups() == ["Voyages"]
    repo.rename_subgroup("Beach", "Shore", "Voyages")
    assert repo.get_subgroups_for_group("Voyages") == ["Shore"]

    # deleting the group orphans the image (SET NULL), doesn't delete it
    repo.delete_group("Voyages")
    out = repo.get_image_by_path(str(img))
    assert out is not None and out["group_name"] is None
    assert repo.get_all_subgroups() == []  # cascade from group

    repo.update_phash(image_id, -12345)
    assert repo.get_all_phashes() == [(image_id, str(img.absolute()), -12345)]
    assert repo.paths_in_db([str(img), "/nope.png"]) == {str(img.absolute())}

    assert repo.delete_image(image_id)
    assert repo.get_image_by_path(str(img)) is None


def test_find_near_duplicates_by_phash(db, tmp_path):
    """DB.6 P3b: PgvectorImageDatabase parity for phash_deduplicator —
    real Hamming-distance sweep over the unified store, not mocked."""
    repo = ImageRepo(db)
    ids = {}
    for name, phash in (
        ("a.png", 0b0000),  # reference
        ("b.png", 0b0001),  # hamming 1 from a
        ("c.png", 0b0011),  # hamming 2 from a
        ("d.png", 0b1111),  # hamming 4 from a — far
    ):
        p = tmp_path / name
        p.write_bytes(b"x")
        ids[name] = repo.add_image(str(p), tags=[])
        repo.update_phash(ids[name], phash)

    near = repo.find_near_duplicates_by_phash(0b0000, threshold=2, limit=10)
    found = {r["id"]: r["hamming_dist"] for r in near}
    assert found == {ids["a.png"]: 0, ids["b.png"]: 1, ids["c.png"]: 2}
    assert ids["d.png"] not in found
    # sorted by ascending distance
    assert [r["id"] for r in near] == [ids["a.png"], ids["b.png"], ids["c.png"]]

    # limit is honored
    assert len(repo.find_near_duplicates_by_phash(0, threshold=10, limit=1)) == 1


def test_find_near_duplicates_signed_64bit_phash(db, tmp_path):
    """Signed BIGINT phashes (high bit set) must use a 64-bit popcount.

    ``bin(a ^ b).count("1")`` reports distance 1 between -1 and 0 because
    Python's bin(-1) is ``'-0b1'``. Real pHashes with the sign bit set
    were therefore matching almost everything at threshold 1.
    """
    repo = ImageRepo(db)
    ids = {}
    for name, phash in (
        ("all_ones.png", -1),       # 0xFFFFFFFFFFFFFFFF
        ("all_but_lsb.png", -2),    # Hamming 1 from -1
        ("zero.png", 0),            # Hamming 64 from -1
    ):
        p = tmp_path / name
        p.write_bytes(b"x")
        ids[name] = repo.add_image(str(p), tags=[])
        repo.update_phash(ids[name], phash)

    near = repo.find_near_duplicates_by_phash(-1, threshold=1, limit=10)
    found = {r["id"]: r["hamming_dist"] for r in near}
    assert found == {
        ids["all_ones.png"]: 0,
        ids["all_but_lsb.png"]: 1,
    }
    assert ids["zero.png"] not in found


def test_find_near_duplicates_synthetic_identical_images(db, tmp_path):
    """Byte-identical generated PNGs cluster; a different pattern does not.

    Solid-colour rasters collapse to the same pHash (DCT DC-only), so this
    uses seeded noise instead of fills.
    """
    import numpy as np
    from PIL import Image

    from middleware.src.core.phash_deduplicator import compute_phash

    repo = ImageRepo(db)

    def write(name: str, seed: int) -> str:
        path = tmp_path / name
        rng = np.random.default_rng(seed)
        arr = rng.integers(0, 255, (32, 32, 3), dtype=np.uint8)
        Image.fromarray(arr).save(path)
        return str(path)

    twin_a = write("twin_a.png", seed=1)
    twin_b = write("twin_b.png", seed=1)
    other = write("other.png", seed=99)
    id_a = repo.add_image(twin_a, tags=[])
    id_b = repo.add_image(twin_b, tags=[])
    id_o = repo.add_image(other, tags=[])

    ha, hb, ho = compute_phash(twin_a), compute_phash(twin_b), compute_phash(other)
    assert ha is not None and ha == hb
    assert ho is not None and ho != ha
    repo.update_phash(id_a, ha)
    repo.update_phash(id_b, hb)
    repo.update_phash(id_o, ho)

    near = repo.find_near_duplicates_by_phash(ha, threshold=0, limit=10)
    assert {r["id"] for r in near} == {id_a, id_b}


def test_image_embedding_backfill_bookkeeping(db, tmp_path):
    """DB.7: count_unembedded/list_unembedded drive the backfill worker's
    work queue; upsert_embedding is a thin owner_id-str-cast wrapper over
    Database.upsert_embedding."""
    pytest.importorskip("numpy")
    repo = ImageRepo(db)
    ids = {}
    for name in ("a.png", "b.png", "c.png"):
        p = tmp_path / name
        p.write_bytes(b"x")
        ids[name] = repo.add_image(str(p), tags=[])

    assert repo.count_unembedded("openclip") == 3
    pending = repo.list_unembedded("openclip", limit=10)
    assert {p for _, p in pending} == {
        str((tmp_path / n).absolute()) for n in ids
    }

    repo.upsert_embedding(ids["a.png"], "openclip", [1.0, 0.0, 0.0])
    assert repo.count_unembedded("openclip") == 2
    remaining_ids = {i for i, _ in repo.list_unembedded("openclip", limit=10)}
    assert remaining_ids == {ids["b.png"], ids["c.png"]}

    # A different model has its own independent backfill queue.
    assert repo.count_unembedded("bge-m3") == 3


def test_delete_image_drops_orphan_embeddings(db, tmp_path):
    """embeddings has no FK to images; delete_image must drop the vector."""
    pytest.importorskip("numpy")
    repo = ImageRepo(db)
    p = tmp_path / "gone.png"
    p.write_bytes(b"x")
    image_id = repo.add_image(str(p), tags=["keep-tag"])
    repo.upsert_embedding(image_id, "openclip", [1.0, 0.0, 0.0])
    assert repo.count_unembedded("openclip") == 0

    assert repo.delete_image(image_id)
    leftover = db.query(
        "SELECT count(*) FROM embeddings WHERE owner_type = 'image' AND owner_id = ?",
        (str(image_id),),
    )
    assert leftover == [(0,)]
    # tag vocabulary stays; only the image↔tag link is cascaded
    assert TagRepo(db).get_all_tags() == ["keep-tag"]
    assert db.query("SELECT count(*) FROM image_tags", ()) == [(0,)]


def test_listings_embedding_backfill_bookkeeping(db):
    """DB.7 (listings side): MediaRepo/EntityRepo get the same
    count_unembedded/list_unembedded/upsert_embedding bookkeeping as
    ImageRepo, just keyed by their own TEXT ids."""
    np = pytest.importorskip("numpy")
    media = MediaRepo(db)
    entities = EntityRepo(db)
    media.save_media(dict(LEGACY_ENTRY))
    entities.save_entity(dict(LEGACY_ENTITY))

    assert media.count_unembedded("bge-m3") == 1
    pending = media.list_unembedded("bge-m3", limit=10)
    assert pending == [("m-1", LEGACY_ENTRY["title"])]

    media.upsert_embedding("m-1", "bge-m3", np.array([1.0, 0.0], dtype=np.float32))
    assert media.count_unembedded("bge-m3") == 0
    assert media.list_unembedded("bge-m3", limit=10) == []
    # A different model has its own independent backfill queue.
    assert media.count_unembedded("openclip") == 1

    assert entities.count_unembedded("bge-m3") == 1
    entities.upsert_embedding(
        "ent-abc12345", "bge-m3", np.array([0.0, 1.0], dtype=np.float32)
    )
    assert entities.count_unembedded("bge-m3") == 0


# ---------------------------------------------------------------------------
# tag repo
# ---------------------------------------------------------------------------


def test_tag_repo_crud_and_merge(db):
    tags = TagRepo(db)
    tags.add_tag("makoto_shinkai", "Artist")
    tags.add_tag("scenery")
    assert tags.get_all_tags_with_categories() == [
        {"name": "makoto_shinkai", "category": "Artist", "color": "#5865f2"},
        {"name": "scenery", "category": "", "color": "#95a5a6"},
    ]
    tags.update_tag_category("scenery", "General")
    tags.rename_tag("scenery", "landscape")
    assert tags.get_all_tags(categories=["General"]) == ["landscape"]

    # merge repoints references
    media = MediaRepo(db)
    media.save_media({"id": "m-1", "title": "X", "tags": "landscape"})
    tags.add_tag("Landscape (dup)", "Tag")
    dup_id = tags.get_tag_id("Landscape (dup)")
    db.execute(
        "INSERT INTO media_tags (media_item_id, tag_id) VALUES (?, ?)",
        ("m-1", dup_id),
    )
    tags.merge_tags("Landscape (dup)", "landscape")
    assert "Landscape (dup)" not in tags.get_all_tags()
    rows = db.query(
        "SELECT count(*) FROM media_tags WHERE media_item_id = 'm-1'", ()
    )
    # UNIQUE tag names: the CSV 'landscape' bound to the existing General tag,
    # and the dup's link merged into the same row (INSERT OR IGNORE dedupe).
    # Plus the auto-created 'X' Copyright self-tag from save_media.
    assert rows == [(2,)]
    # The listing's tags CSV still reconstructs (non-Genre, non-Copyright links).
    assert media.get_media("m-1")["tags"] == "landscape"


def test_tag_repo_popular_tags_with_uses(db, tmp_path):
    """#733: PromptEdit corpus — (tag, category, uses) ranked by usage."""
    tags = TagRepo(db)
    images = ImageRepo(db)
    tags.add_tag("1girl", "General")
    tags.add_tag("1boy", "General")
    tags.add_tag("obscure_tag")

    for name in ("a.png", "b.png", "c.png"):
        p = tmp_path / name
        p.write_bytes(b"x")
        images.add_image(str(p), tags=["1girl"])
    p = tmp_path / "d.png"
    p.write_bytes(b"x")
    images.add_image(str(p), tags=["1boy"])

    rows = tags.popular_tags_with_uses()
    by_tag = {tag: (category, uses) for tag, category, uses in rows}
    assert by_tag["1girl"] == ("General", 3)
    assert by_tag["1boy"] == ("General", 1)
    assert by_tag["obscure_tag"] == ("", 0)
    assert rows[0][0] == "1girl"  # usage desc, name tiebreak


# ---------------------------------------------------------------------------
# search repo
# ---------------------------------------------------------------------------


@pytest.fixture()
def populated(db, tmp_path):
    images = ImageRepo(db)
    specs = [
        ("a.png", "Trips", "Beach", ["sunset"]),
        ("b.jpg", "Trips", "City", ["night"]),
        ("c.png", "Art", None, ["sunset", "night"]),
    ]
    for name, group, sub, tag_list in specs:
        p = tmp_path / name
        p.write_bytes(b"x")
        images.add_image(str(p), group_name=group, subgroup_name=sub, tags=tag_list)
    return db


def test_search_files_filters(populated):
    search = SearchRepo(populated)
    assert len(search.search_files()) == 3
    assert {r["filename"] for r in search.search_files(group_name="trips")} == {
        "a.png", "b.jpg"
    }
    assert [r["filename"] for r in search.search_files(subgroup_name="beach")] == ["a.png"]
    assert {r["filename"] for r in search.search_files(tags=["sunset"])} == {
        "a.png", "c.png"
    }
    assert {r["filename"] for r in search.search_files(input_formats=["png"])} == {
        "a.png", "c.png"
    }
    assert [r["filename"] for r in search.search_files(filename_pattern="b")] == ["b.jpg"]
    result = search.search_files(tags=["sunset"], input_formats=["png"], group_name="Art")
    assert [r["filename"] for r in result] == ["c.png"]
    assert result[0]["tags"] == ["night", "sunset"]

    # Test multi-group and multi-subgroup search support
    assert {r["filename"] for r in search.search_files(group_names=["Trips", "Art"])} == {
        "a.png", "b.jpg", "c.png"
    }
    assert {r["filename"] for r in search.search_files(group_names=["Art"])} == {
        "c.png"
    }
    assert {r["filename"] for r in search.search_files(subgroup_names=["Beach", "City"])} == {
        "a.png", "b.jpg"
    }
    assert {r["filename"] for r in search.search_files(group_names=["Trips"], subgroup_names=["Beach"])} == {
        "a.png"
    }



def test_text_search_media_and_entities(db):
    MediaRepo(db).save_media(
        {"id": "m-1", "title": "Cowboy Bebop", "review": "space bounty hunters"}
    )
    EntityRepo(db).save_entity(
        {"id": "e-1", "name": "Yoko Kanno", "notes": "composer"}
    )
    search = SearchRepo(db)
    assert search.search_media_text("bounty") == ["m-1"]
    assert search.search_media_text("cowboy be") == ["m-1"]  # prefix match
    assert search.search_media_text("zelda") == []
    assert search.search_entities_text("kanno") == ["e-1"]
    assert search.search_entities_text('"quoted" AND (junk') == []  # no FTS injection


def test_advanced_media_search(db):
    media = MediaRepo(db)
    entities = EntityRepo(db)
    entities.save_entity({"id": "e-1", "name": "A"})
    media.save_media({"id": "m-1", "title": "One", "genres": "Action, Drama",
                      "tags": "mecha", "associated_entities": ["e-1"]})
    media.save_media({"id": "m-2", "title": "Two", "genres": "Drama", "tags": ""})
    media.save_media({"id": "m-3", "title": "Three", "genres": "Comedy",
                      "tags": "mecha"})
    search = SearchRepo(db)

    # AND: genre Drama AND tag mecha -> only m-1
    assert search.advanced_media_search(
        {"include_genres": ["Drama"], "include_tags": ["mecha"], "match_mode": "AND"}
    ) == ["m-1"]
    # OR: Drama or mecha -> m-1, m-2, m-3
    assert set(search.advanced_media_search(
        {"include_genres": ["Drama"], "include_tags": ["mecha"], "match_mode": "OR"}
    )) == {"m-1", "m-2", "m-3"}
    # Exclusion beats inclusion
    assert search.advanced_media_search(
        {"include_genres": ["Drama"], "exclude_entities": ["e-1"], "match_mode": "AND"}
    ) == ["m-2"]
    # No criteria -> everything
    assert set(search.advanced_media_search({})) == {"m-1", "m-2", "m-3"}


def test_filter_media_search_and_combos(db):
    """SearchRepo.filter_media — the default gallery path (DB.5 deferred
    piece): search box + type/status combos + optional Advanced Search
    criteria, all evaluated in SQL instead of the old Python full-list scan."""
    entities = EntityRepo(db)
    entities.save_entity({"id": "e-1", "name": "Yoko Kanno"})
    media = MediaRepo(db)
    media.save_media({
        "id": "m-1", "title": "Cowboy Bebop", "type": "Anime", "status": "Completed",
        "creator": "Sunrise", "genres": "Sci-Fi", "tags": "space",
        "associated_entities": ["e-1"],
    })
    media.save_media({
        "id": "m-2", "title": "Trigun", "type": "Anime", "status": "Watching",
        "creator": "Madhouse", "genres": "Western", "tags": "gunman",
    })
    media.save_media({
        "id": "m-3", "title": "Berserk", "type": "Manga", "status": "Completed",
        "creator": "Hakusensha", "genres": "Dark Fantasy", "tags": "",
    })
    search = SearchRepo(db)

    # No filters -> everything.
    assert set(search.filter_media()) == {"m-1", "m-2", "m-3"}

    # Search box: title match.
    assert search.filter_media(search_query="bebop") == ["m-1"]
    # Search box: creator match.
    assert search.filter_media(search_query="madhouse") == ["m-2"]
    # Search box: tag match.
    assert search.filter_media(search_query="gunman") == ["m-2"]
    # Search box: genre match (genres are stored as Genre-typed tags).
    assert search.filter_media(search_query="sci-fi") == ["m-1"]
    # Search box: associated entity name match.
    assert search.filter_media(search_query="kanno") == ["m-1"]
    # Search box: no match.
    assert search.filter_media(search_query="zzzznope") == []

    # Type combo.
    assert set(search.filter_media(type_filter="Anime")) == {"m-1", "m-2"}
    # Status combo.
    assert set(search.filter_media(status_filter="Completed")) == {"m-1", "m-3"}
    # Combined type + status.
    assert search.filter_media(type_filter="Anime", status_filter="Completed") == ["m-1"]

    # Advanced Search criteria composes with the search box / combos.
    assert search.filter_media(
        type_filter="Anime",
        advanced_criteria={"include_tags": ["gunman"]},
    ) == ["m-2"]


def test_filter_media_sort_keys(db):
    media = MediaRepo(db)
    media.save_media({
        "id": "m-1", "title": "Charlie", "type": "B", "status": "Y",
        "personal_rating": 5, "episodes": 12, "current_episode": 3,
        "date_watched": "2026-01-01", "tags": "zzz",
    })
    media.save_media({
        "id": "m-2", "title": "Alpha", "type": "A", "status": "X",
        "personal_rating": 9, "episodes": 26, "current_episode": 26,
        "date_watched": "2026-03-01", "tags": "aaa",
    })
    media.save_media({
        "id": "m-3", "title": "Bravo", "type": "C", "status": "Z",
        "personal_rating": 1, "episodes": 1, "current_episode": 0,
        "date_watched": "2026-02-01", "tags": "mmm",
    })
    search = SearchRepo(db)

    assert search.filter_media(sort_key="title") == ["m-2", "m-3", "m-1"]
    assert search.filter_media(sort_key="title", descending=True) == ["m-1", "m-3", "m-2"]
    assert search.filter_media(sort_key="type") == ["m-2", "m-1", "m-3"]
    assert search.filter_media(sort_key="status") == ["m-2", "m-1", "m-3"]
    assert search.filter_media(sort_key="rating") == ["m-3", "m-1", "m-2"]
    assert search.filter_media(sort_key="episodes") == ["m-3", "m-1", "m-2"]
    assert search.filter_media(sort_key="current_episode") == ["m-3", "m-1", "m-2"]
    assert search.filter_media(sort_key="date") == ["m-1", "m-3", "m-2"]
    assert search.filter_media(sort_key="tags") == ["m-2", "m-3", "m-1"]
    # Unknown sort key falls back to title.
    assert search.filter_media(sort_key="nonsense") == search.filter_media(sort_key="title")


def test_filter_entities_search_and_combos(db):
    """SearchRepo.filter_entities — replaces the old per-keystroke O(N·M)
    content-title-map rebuild with one SQL query."""
    entities = EntityRepo(db)
    media = MediaRepo(db)
    media.save_media({"id": "m-1", "title": "Cowboy Bebop"})
    entities.save_entity({
        "id": "e-1", "name": "Yoko Kanno", "notes": "composer", "type": "Person",
        "role": "Composer", "associated_content": ["m-1"],
    })
    entities.save_entity({
        "id": "e-2", "name": "Shinichiro Watanabe", "notes": "director",
        "type": "Person", "role": "Director",
    })
    entities.save_entity({
        "id": "e-3", "name": "Studio Sunrise", "notes": "", "type": "Studio",
        "role": "Producer",
    })
    search = SearchRepo(db)

    assert set(search.filter_entities()) == {"e-1", "e-2", "e-3"}
    # Search box: name match.
    assert search.filter_entities(search_query="watanabe") == ["e-2"]
    # Search box: notes match.
    assert search.filter_entities(search_query="composer") == ["e-1"]
    # Search box: associated series title match.
    assert search.filter_entities(search_query="bebop") == ["e-1"]
    # Search box: no match.
    assert search.filter_entities(search_query="zzzznope") == []

    # Type combo.
    assert set(search.filter_entities(type_filter="Person")) == {"e-1", "e-2"}
    # Role combo.
    assert search.filter_entities(role_filter="Producer") == ["e-3"]


def test_advanced_entity_search(db):
    """SearchRepo.filter_entities(advanced_criteria=...) -- Advanced Search
    for Entity Listings: peer associations (entity_entity) instead of
    media_entity, and tags with no Tag/Genre split (entities have no genre
    concept -- see EntityRepo._assemble's entity["tags"])."""
    entities = EntityRepo(db)
    entities.save_entity({"id": "e-1", "name": "Alice"})
    entities.save_entity({"id": "e-2", "name": "Bob", "associated_entities": ["e-1"]})
    entities.save_entity({"id": "e-3", "name": "Carol"})
    entities.add_tag("e-1", "blue hair")
    entities.add_tag("e-2", "blue hair")
    entities.add_tag("e-3", "green hair")
    search = SearchRepo(db)

    # Tag inclusion.
    assert set(search.filter_entities(
        advanced_criteria={"include_tags": ["blue hair"], "match_mode": "AND"},
    )) == {"e-1", "e-2"}

    # Peer inclusion: entities associated with e-1 -> e-2 (undirected).
    assert search.filter_entities(
        advanced_criteria={"include_entities": ["e-1"], "match_mode": "AND"},
    ) == ["e-2"]

    # Peer exclusion beats inclusion: e-2 is a peer of e-1, so excluding
    # "entities associated with e-1" drops e-2 even though it has the tag.
    assert search.filter_entities(
        advanced_criteria={
            "include_tags": ["blue hair"],
            "exclude_entities": ["e-1"],
            "match_mode": "AND",
        },
    ) == ["e-1"]

    # OR mode across tags.
    assert set(search.filter_entities(
        advanced_criteria={
            "include_tags": ["blue hair", "green hair"],
            "match_mode": "OR",
        },
    )) == {"e-1", "e-2", "e-3"}

    # No criteria -> everything.
    assert set(search.filter_entities(advanced_criteria={})) == {"e-1", "e-2", "e-3"}


def test_entity_tags_field_reflects_own_tags(db):
    """EntityRepo._assemble's entity["tags"] -- flattened CSV of the
    entity's own tags (any category), mirroring MediaRepo's entry["tags"]/
    entry["genres"] split but without a Genre bucket (not a concept for
    entities)."""
    entities = EntityRepo(db)
    entities.save_entity({"id": "e-1", "name": "Alice"})
    entities.add_tag("e-1", "blue hair")
    entities.add_tag("e-1", "outdoor", "General")

    entity = entities.get_entity("e-1")
    tags = {t.strip() for t in entity["tags"].split(",")}
    # Includes the auto-created self tag (save_entity always tags an entity
    # with its own name under "Character") plus the two explicitly added.
    assert {"Alice", "blue hair", "outdoor"} <= tags


def test_filter_entities_sort_keys(db):
    entities = EntityRepo(db)
    entities.save_entity({
        "id": "e-1", "name": "Charlie", "rating": 5, "type": "B", "role": "Y",
        "date_added": "2026-01-01",
        "credit_list": [{"title": "One"}, {"title": "Two"}],
    })
    entities.save_entity({
        "id": "e-2", "name": "Alpha", "rating": 9, "type": "A", "role": "X",
        "date_added": "2026-03-01",
    })
    entities.save_entity({
        "id": "e-3", "name": "Bravo", "rating": 1, "type": "C", "role": "Z",
        "date_added": "2026-02-01",
        "credit_list": [{"title": "One"}],
    })
    search = SearchRepo(db)

    assert search.filter_entities(sort_key="name") == ["e-2", "e-3", "e-1"]
    assert search.filter_entities(sort_key="name", descending=True) == ["e-1", "e-3", "e-2"]
    assert search.filter_entities(sort_key="rating") == ["e-3", "e-1", "e-2"]
    assert search.filter_entities(sort_key="type") == ["e-2", "e-1", "e-3"]
    assert search.filter_entities(sort_key="role") == ["e-2", "e-1", "e-3"]
    assert search.filter_entities(sort_key="date_added") == ["e-1", "e-3", "e-2"]
    assert search.filter_entities(sort_key="credits_count") == ["e-2", "e-3", "e-1"]
    # Unknown sort key falls back to name.
    assert (
        search.filter_entities(sort_key="nonsense")
        == search.filter_entities(sort_key="name")
    )


def test_semantic_image_search_with_prefilter(populated):
    np = pytest.importorskip("numpy")
    search = SearchRepo(populated)
    ids = {r["filename"]: r["id"] for r in search.search_files()}
    vecs = {
        "a.png": [1.0, 0.0],
        "b.jpg": [0.9, 0.1],
        "c.png": [0.0, 1.0],
    }
    for name, vec in vecs.items():
        populated.upsert_embedding(
            "image", str(ids[name]), "metaclip", np.array(vec, dtype=np.float32)
        )
    q = np.array([1.0, 0.0], dtype=np.float32)

    hits = search.semantic_image_search(q, top_k=2)
    assert [h[0] for h in hits] == [ids["a.png"], ids["b.jpg"]]
    assert hits[0][2].endswith("a.png")

    # Structured prefilter composes with vector search.
    hits = search.semantic_image_search(q, top_k=5, group_name="Art")
    assert [h[0] for h in hits] == [ids["c.png"]]
    hits = search.semantic_image_search(q, top_k=5, tags=["night"], input_formats=["jpg"])
    assert [h[0] for h in hits] == [ids["b.jpg"]]


def test_semantic_media_and_entity_search(db):
    """DB.7 (listings side): knn over media_item/entity embeddings,
    mirroring test_semantic_image_search_with_prefilter above."""
    np = pytest.importorskip("numpy")
    media = MediaRepo(db)
    entities = EntityRepo(db)
    search = SearchRepo(db)

    media.save_media(dict(LEGACY_ENTRY, id="m-1", title="A", type="Anime", episode_list=[]))
    media.save_media(dict(LEGACY_ENTRY, id="m-2", title="B", type="Manga", episode_list=[]))
    media.upsert_embedding("m-1", "bge-m3", np.array([1.0, 0.0], dtype=np.float32))
    media.upsert_embedding("m-2", "bge-m3", np.array([0.0, 1.0], dtype=np.float32))

    entities.save_entity(dict(LEGACY_ENTITY, id="e-1", name="Alpha", type="Person", credit_list=[]))
    entities.save_entity(dict(LEGACY_ENTITY, id="e-2", name="Beta", type="Organization", credit_list=[]))
    entities.upsert_embedding("e-1", "bge-m3", np.array([1.0, 0.0], dtype=np.float32))
    entities.upsert_embedding("e-2", "bge-m3", np.array([0.0, 1.0], dtype=np.float32))

    q = np.array([1.0, 0.0], dtype=np.float32)

    hits = search.semantic_media_search(q, top_k=2)
    assert [h[0] for h in hits] == ["m-1", "m-2"]
    assert hits[0][2] == "A"

    hits = search.semantic_media_search(q, top_k=5, type_filter="Manga")
    assert [h[0] for h in hits] == ["m-2"]

    hits = search.semantic_entity_search(q, top_k=2)
    assert [h[0] for h in hits] == ["e-1", "e-2"]
    assert hits[0][2] == "Alpha"

    hits = search.semantic_entity_search(q, top_k=5, type_filter="Organization")
    assert [h[0] for h in hits] == ["e-2"]


# ---------------------------------------------------------------------------
# maintenance
# ---------------------------------------------------------------------------


def test_foreign_key_check_clean_after_valid_ops(db, tmp_path):
    """Management.foreign_key_check is empty after a well-formed library write."""
    p = tmp_path / "a.png"
    p.write_bytes(b"x")
    ImageRepo(db).add_image(str(p), group_name="G", subgroup_name="S", tags=["t"])
    maint = Management(db)
    assert maint.integrity_check()
    assert maint.foreign_key_check() == []


def test_entity_entity_check_rejects_unordered_pair(db):
    entities = EntityRepo(db)
    entities.save_entity({"id": "ent-a", "name": "A"})
    entities.save_entity({"id": "ent-b", "name": "B"})
    with pytest.raises(RuntimeError):
        db.execute(
            "INSERT INTO entity_entity (entity_a, entity_b) VALUES (?, ?)",
            ("ent-b", "ent-a"),
        )
    db.execute(
        "INSERT INTO entity_entity (entity_a, entity_b) VALUES (?, ?)",
        ("ent-a", "ent-b"),
    )
    assert Management(db).foreign_key_check() == []


def test_maintenance_statistics(populated):
    stats = Management(populated).statistics()
    assert stats["total_images"] == 3
    assert stats["total_groups"] == 2
    assert stats["total_subgroups"] == 2
    assert stats["total_tags"] == 2
    assert stats["total_file_size"] == 3
    assert stats["schema_version"] == session.SCHEMA_VERSION


def test_reset_requires_verified_backup(populated, tmp_path, monkeypatch):
    maint = Management(populated)
    from middleware.backups import backup_all

    monkeypatch.setattr(backup_all, "PRE_UNIFIED_DIR", tmp_path / "none")
    with pytest.raises(RuntimeError, match="no backup manifest"):
        maint.reset_database()

    # With a verified backup it wipes rows but keeps schema_meta.
    monkeypatch.setattr(backup_all, "LISTINGS_DB", tmp_path / "l.db")
    (tmp_path / "l.db").write_bytes(b"x")
    monkeypatch.setattr(backup_all, "SECRETS_DIR", tmp_path / "nosecrets")
    manifest = backup_all.run_backup(tmp_path / "bk")
    maint.reset_database(
        backup_manifest_path=Path(manifest["backup_dir"]) / "manifest.json"
    )
    assert maint.statistics()["total_images"] == 0
    assert populated.schema_version() == session.SCHEMA_VERSION
