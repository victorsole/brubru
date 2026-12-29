"""B203: the public sandbox key takes none of its owner's three places and cannot be revoked from the panel."""
from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker

from services.api_keys.scopes import all_self_serve_scopes
from tests import pg_cluster

SCOPES = all_self_serve_scopes()[:1]

pytestmark = pytest.mark.skipif(not pg_cluster.AVAILABLE, reason="no PostgreSQL binaries")


@pytest.fixture(scope="module")
def engine():
    from models.api_key import ApiKey
    from models.user import User

    with pg_cluster.cluster() as eng:
        for model in (User, ApiKey):
            model.__table__.create(eng)
        yield eng


@pytest.fixture()
def account(engine):
    """A user holding the sandbox key, plus two ordinary keys."""
    import uuid

    from models.api_key import ApiKey
    from models.user import User

    db = sessionmaker(bind=engine)()
    db.query(ApiKey).delete()
    user = User(email=f"{uuid.uuid4().hex}@example.eu", password_hash="x", full_name="T", role="admin")
    db.add(user)
    db.flush()
    keys = {}
    for name, sandbox in (("sandbox", True), ("one", False), ("two", False)):
        _plain, key = ApiKey.generate(user.id, name=name, scopes=SCOPES, expires_in_days=30,
                                      is_sandbox=sandbox)
        db.add(key)
        keys[name] = key
    db.commit()
    yield db, user, keys
    db.close()


def test_it_takes_no_place_under_the_cap(account):
    from api import me_api_keys as routes

    db, user, _keys = account
    assert routes._count_active_keys(db, user.id) == 2
    minted = routes.mint_my_api_key(
        routes.CreateKeyRequest(name="three", scopes=SCOPES, expires_in_days=30), db=db, user=user)
    assert minted.name == "three"
    with pytest.raises(HTTPException) as refused:
        routes.mint_my_api_key(
            routes.CreateKeyRequest(name="four", scopes=SCOPES, expires_in_days=30), db=db, user=user)
    assert refused.value.status_code == 409 and refused.value.detail["active_count"] == 3


def test_it_cannot_be_revoked_by_its_owner(account):
    from api import me_api_keys as routes

    db, user, keys = account
    with pytest.raises(HTTPException) as refused:
        routes.revoke_my_api_key(keys["sandbox"].id, db=db, user=user)
    assert refused.value.status_code == 403 and "sandbox" in refused.value.detail
    db.refresh(keys["sandbox"])
    assert keys["sandbox"].revoked_at is None

    routes.revoke_my_api_key(keys["one"].id, db=db, user=user)
    db.refresh(keys["one"])
    assert keys["one"].revoked_at is not None


def test_the_list_says_which_key_it_is(account):
    from api import me_api_keys as routes

    db, user, _keys = account
    assert {k.name: k.is_sandbox for k in routes.list_my_api_keys(db=db, user=user)} == {
        "sandbox": True, "one": False, "two": False}
