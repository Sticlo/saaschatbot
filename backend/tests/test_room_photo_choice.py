"""Fotos de habitaciones: se elige por lo que el cliente nombra o por cuántas personas son."""
from __future__ import annotations

import uuid

import pytest

from app.application.ai.ai_shortcut_service import infer_photo_ref, party_size, product_capacity
from app.application.products.product_service import product_ref
from app.domain.entities import Product


def _room(name, details, n):
    return Product(
        id=uuid.UUID(int=((0xA0B1C2D3 + n * 0x11111111) << 96) + n),
        name=name,
        price_cop=None,
        stock=None,
        details=details,
        photos=["assets/t/x.jpg"],
    )


ROOMS = [
    _room("Habitación Sencilla (1 persona)", "Precio por noche: $55.000 para 1 persona.", 1),
    _room("Habitación Doble (2 personas)", "Precio por noche: $70.000 para 2 personas.", 2),
    _room("Habitación Familiar", "Precio por noche: $130.000, de 2 a 4 personas.", 3),
]
SENCILLA, DOBLE, FAMILIAR = (product_ref(r) for r in ROOMS)
SHOW = "Claro 😊 Mira la habitación 👇"


@pytest.mark.parametrize(
    "client_text, expected",
    [
        ("quiero una habitación para dos personas", DOBLE),
        ("somos 2, cuánto vale", DOBLE),
        ("habitación para 2 personas, me muestras fotos?", DOBLE),
        ("hola, una habitación para mi y mi pareja", DOBLE),
        ("necesito habitación para 4 personas", FAMILIAR),
        ("cotización habitación para 3 personas", FAMILIAR),
        ("para una noche, somos 3 amigos", FAMILIAR),
        ("busco para 5 personas", FAMILIAR),
        ("para 1 persona, me muestras fotos?", SENCILLA),
        ("solo yo, me envías foto de la habitación", SENCILLA),
        # Lo que el cliente nombra manda sobre el conteo.
        ("quiero la sencilla, somos 2", SENCILLA),
        ("cuánto vale la familiar", FAMILIAR),
    ],
)
def test_photo_matches_the_room_the_client_needs(client_text, expected):
    assert infer_photo_ref(SHOW, client_text, ROOMS) == expected


def test_party_size_from_the_recent_thread():
    ref = infer_photo_ref("Mira 👇 la habitación", "muéstrame la habitación", ROOMS, ("para dos personas", "hola"))
    assert ref == DOBLE


@pytest.mark.parametrize("client_text", ["fotos", "una habitación para un fin de semana"])
def test_without_clues_it_asks_instead_of_guessing(client_text):
    assert infer_photo_ref(SHOW, client_text, ROOMS) is None


def test_party_size_and_capacity_parsing():
    assert party_size("somos cuatro") == 4
    assert party_size("para una noche") is None
    assert party_size("con mi novia") == 2
    assert product_capacity(ROOMS[0]) == (1, 1)
    assert product_capacity(ROOMS[1]) == (2, 2)
    assert product_capacity(ROOMS[2]) == (2, 4)
