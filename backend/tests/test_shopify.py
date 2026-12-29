"""Shopify queda en Escala: conecta la tienda, trae el catálogo y la IA consulta stock."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.application.integrations import shopify_service
from tests.conftest import requires_db

pytestmark = requires_db

TOKEN = "shpat_" + ("a" * 32)


def _register(client: TestClient) -> dict:
    tag = uuid.uuid4().hex[:8]
    email = f"shop-{tag}@test.com"
    response = client.post(
        "/api/v1/auth/register",
        json={
            "business_name": f"Tienda {tag}",
            "owner_name": "Dueña",
            "email": email,
            "password": "password123",
            "accept_legal": True,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return {"headers": {"Authorization": f"Bearer {body['access_token']}"}, "email": email}


def _pay(email: str, slug: str) -> None:
    from app.application.billing.plan_service import get_plan_by_slug
    from app.domain.entities import Subscription, User
    from app.infrastructure.persistence.database import SessionLocal

    end = datetime.now(timezone.utc) + timedelta(days=20)
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        plan = get_plan_by_slug(db, slug)
        sub = db.query(Subscription).filter(Subscription.tenant_id == user.tenant_id).one()
        sub.plan_id = plan.id
        sub.status = "active"
        sub.trial_ends_at = None
        sub.current_period_start = end - timedelta(days=30)
        sub.current_period_end = end
        db.commit()


def _fake_graphql(shop, token, query, variables=None):
    assert shop == "mitienda.myshopify.com"
    assert token == TOKEN
    if "shop {" in query:
        return {"shop": {"name": "Mi Tienda", "currencyCode": "COP", "myshopifyDomain": shop}}
    product = {
        "title": "Tenis blancos",
        "status": "ACTIVE",
        "variants": {"nodes": [{"id": "gid://shopify/ProductVariant/1", "title": "38", "price": "180000.00", "inventoryQuantity": 4}]},
    }
    if "Search" in query or "products(first: 8" in query:
        return {"products": {"nodes": [product]}}
    return {"products": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [product]}}


def test_shop_domain_only_accepts_myshopify():
    assert shopify_service.normalize_shop("MiTienda") == "mitienda.myshopify.com"
    assert shopify_service.normalize_shop("https://mitienda.myshopify.com/admin") == "mitienda.myshopify.com"
    try:
        shopify_service.normalize_shop("https://evil.example")
        assert False
    except shopify_service.ShopifyError:
        pass


def test_basico_and_pro_cannot_connect_shopify(client: TestClient):
    for slug in ("basico", "pro", "actual"):
        account = _register(client)
        _pay(account["email"], slug)
        summary = client.get("/api/v1/subscriptions/me", headers=account["headers"]).json()
        assert summary["shopify_allowed"] is False
        blocked = client.post(
            "/api/v1/shopify/connect",
            headers=account["headers"],
            json={"shop": "mitienda", "token": TOKEN},
        )
        assert blocked.status_code == 400
        assert blocked.json()["detail"] == "Conectar Shopify va en el plan Escala."


def test_escala_connects_shopify_and_hides_the_token(client: TestClient, monkeypatch):
    monkeypatch.setattr(shopify_service, "_graphql", _fake_graphql)
    account = _register(client)
    _pay(account["email"], "escala")
    connected = client.post(
        "/api/v1/shopify/connect",
        headers=account["headers"],
        json={"shop": "mitienda", "token": TOKEN},
    )
    assert connected.status_code == 200, connected.text
    body = connected.json()
    assert body["connected"] is True
    assert body["shop_name"] == "Mi Tienda"
    assert body["product_count"] == 1
    assert "token" not in body
    assert TOKEN not in connected.text

    rows = client.get("/api/v1/products", headers=account["headers"]).json()
    assert any(row["name"] == "Tenis blancos - 38" and row["price_cop"] == 180000 and row["stock"] == 4 for row in rows)

    from app.domain.entities import User
    from app.infrastructure.persistence.database import SessionLocal

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == account["email"]).one()
        found = shopify_service.run_shopify_tool(user.tenant_id, "shopify_buscar_producto", {"consulta": "tenis"})
    assert "Tenis blancos - 38" in found
    assert "quedan 4" in found
    assert TOKEN not in found
