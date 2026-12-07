"""Phase 1 integration and security tests against live Neon Postgres + RLS."""

import uuid

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import delete, func, select

from app.core.security import _policy_cache
from app.db.models import Layer, Tenant, User
from app.db.session import dispose_engine, get_session_factory, set_tenant_context
from app.main import app


async def _cleanup_tenants(tenant_ids: list[uuid.UUID]) -> None:
    if not tenant_ids:
        return
    factory = get_session_factory()
    async with factory() as session:
        await session.execute(delete(Tenant).where(Tenant.id.in_(tenant_ids)))
        await session.commit()


@pytest.mark.asyncio
async def test_phase1_onboarding_invite_layers_rls_and_revocation() -> None:
    created_tenant_ids: list[uuid.UUID] = []
    _policy_cache.clear()

    slug_a = f"test-orga-{uuid.uuid4().hex[:8]}"
    slug_b = f"test-orgb-{uuid.uuid4().hex[:8]}"

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. Signup Org A & Org B
            res_a = await client.post(
                "/orgs/signup",
                json={
                    "org_name": "Test Org A",
                    "org_slug": slug_a,
                    "domain": "orga.com",
                    "owner_email": "ceo@orga.com",
                    "owner_name": "Alice CEO",
                    "password": "Password123!",
                },
            )
            assert res_a.status_code == 201, res_a.text
            data_a = res_a.json()
            org_a_id = uuid.UUID(data_a["tenant"]["id"])
            created_tenant_ids.append(org_a_id)
            owner_a_token = data_a["access_token"]
            layers_a = data_a["layers"]
            assert [l["rank"] for l in layers_a] == [100, 200, 300, 400]
            l1_id, l2_id, l3_id, l4_id = [l["id"] for l in layers_a]

            res_b = await client.post(
                "/orgs/signup",
                json={
                    "org_name": "Test Org B",
                    "org_slug": slug_b,
                    "domain": "orgb.com",
                    "owner_email": "ceo@orgb.com",
                    "owner_name": "Bob CEO",
                    "password": "Password123!",
                },
            )
            assert res_b.status_code == 201, res_b.text
            data_b = res_b.json()
            org_b_id = uuid.UUID(data_b["tenant"]["id"])
            created_tenant_ids.append(org_b_id)
            owner_b_token = data_b["access_token"]
            b_l1_id = data_b["layers"][0]["id"]

            # 2. Org A invites an L1 intern
            inv_res = await client.post(
                "/users/invite",
                headers={"Authorization": f"Bearer {owner_a_token}"},
                json={
                    "email": "intern@orga.com",
                    "full_name": "Ian Intern",
                    "layer_id": l1_id,
                    "role": "MEMBER",
                },
            )
            assert inv_res.status_code == 201, inv_res.text
            inv_data = inv_res.json()
            intern_id = inv_data["user"]["id"]
            invite_token = inv_data["invite_token"]
            assert inv_data["user"]["status"] == "INVITED"

            # Unaccepted INVITED user cannot log in
            login_unaccepted = await client.post(
                "/auth/login",
                json={"org_slug": slug_a, "email": "intern@orga.com", "password": "Password123!"},
            )
            assert login_unaccepted.status_code == 403

            # Token type confusion guard: invite_token cannot be used as Bearer access token
            bad_bearer = await client.get(
                "/auth/me",
                headers={"Authorization": f"Bearer {invite_token}"},
            )
            assert bad_bearer.status_code == 401

            # Access token cannot be used on accept-invite
            bad_accept = await client.post(
                "/auth/accept-invite",
                json={
                    "invite_token": owner_a_token,
                    "full_name": "Hacker",
                    "password": "Password123!",
                },
            )
            assert bad_accept.status_code == 401

            # 3. Intern accepts invite -> ACTIVE + receives JWT
            accept_res = await client.post(
                "/auth/accept-invite",
                json={
                    "invite_token": invite_token,
                    "full_name": "Ian Intern",
                    "password": "InternPass123!",
                },
            )
            assert accept_res.status_code == 200, accept_res.text
            intern_token = accept_res.json()["access_token"]

            # L1 sees only [L1] in /auth/me and GET /layers (no existence leak of L2-L4)
            me_intern = await client.get(
                "/auth/me",
                headers={"Authorization": f"Bearer {intern_token}"},
            )
            assert me_intern.status_code == 200
            assert me_intern.json()["allowed_layer_ids"] == [l1_id]

            layers_intern = await client.get(
                "/layers",
                headers={"Authorization": f"Bearer {intern_token}"},
            )
            assert layers_intern.status_code == 200
            assert [l["id"] for l in layers_intern.json()] == [l1_id]

            # Regular MEMBER cannot call admin routes
            forbidden_create = await client.post(
                "/layers",
                headers={"Authorization": f"Bearer {intern_token}"},
                json={"name": "Fake Layer"},
            )
            assert forbidden_create.status_code == 403

            # 4. Admin inserts L2.5 between L2 and L3 (midpoint rank = 250)
            l25_res = await client.post(
                "/layers",
                headers={"Authorization": f"Bearer {owner_a_token}"},
                json={"name": "L2.5 - Senior", "insert_after_layer_id": l2_id},
            )
            assert l25_res.status_code == 201, l25_res.text
            l25_data = l25_res.json()
            assert l25_data["rank"] == 250
            l25_id = l25_data["id"]

            # Promote intern to L2.5 -> cache invalidated immediately -> sees [L1, L2, L2.5]
            promo_res = await client.patch(
                f"/users/{intern_id}/layer",
                headers={"Authorization": f"Bearer {owner_a_token}"},
                json={"layer_id": l25_id},
            )
            assert promo_res.status_code == 200
            me_after_promo = await client.get(
                "/auth/me",
                headers={"Authorization": f"Bearer {intern_token}"},
            )
            assert me_after_promo.json()["allowed_layer_ids"] == [l1_id, l2_id, l25_id]

            # Reorder layers without unique rank collisions
            reorder_res = await client.patch(
                "/layers/reorder",
                headers={"Authorization": f"Bearer {owner_a_token}"},
                json={"ordered_layer_ids": [l1_id, l2_id, l25_id, l3_id, l4_id]},
            )
            assert reorder_res.status_code == 200
            assert [l["rank"] for l in reorder_res.json()] == [100, 200, 300, 400, 500]

            # Cannot delete a layer that still has users assigned
            del_busy = await client.delete(
                f"/layers/{l25_id}",
                headers={"Authorization": f"Bearer {owner_a_token}"},
            )
            assert del_busy.status_code == 409

            # 5. Cross-tenant isolation: Org A cannot touch Org B's layer or see Org B's users
            cross_patch = await client.patch(
                f"/layers/{b_l1_id}",
                headers={"Authorization": f"Bearer {owner_a_token}"},
                json={"name": "Hijacked"},
            )
            assert cross_patch.status_code == 404

            users_b = await client.get(
                "/users",
                headers={"Authorization": f"Bearer {owner_b_token}"},
            )
            assert len(users_b.json()) == 1
            assert users_b.json()[0]["email"] == "ceo@orgb.com"

            # Direct unfiltered SQL check under RLS returns ONLY Org A's 2 users
            factory = get_session_factory()
            async with factory() as session:
                await set_tenant_context(session, org_a_id)
                visible_users = (
                    await session.execute(select(func.count()).select_from(User))
                ).scalar_one()
                visible_layers = (
                    await session.execute(select(func.count()).select_from(Layer))
                ).scalar_one()
                assert visible_users == 2
                assert visible_layers == 5

            # 6. Owner cannot self-revoke; revoking intern takes effect immediately
            self_revoke = await client.patch(
                f"/users/{data_a['user']['id']}/status",
                headers={"Authorization": f"Bearer {owner_a_token}"},
                json={"status": "REVOKED"},
            )
            assert self_revoke.status_code == 400

            revoke_res = await client.patch(
                f"/users/{intern_id}/status",
                headers={"Authorization": f"Bearer {owner_a_token}"},
                json={"status": "REVOKED"},
            )
            assert revoke_res.status_code == 200

            after_revoke = await client.get(
                "/auth/me",
                headers={"Authorization": f"Bearer {intern_token}"},
            )
            assert after_revoke.status_code == 401
    finally:
        await _cleanup_tenants(created_tenant_ids)
        await dispose_engine()
