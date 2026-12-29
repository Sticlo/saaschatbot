"""El cotizador separa el producto de la frase y no inventa el nombre de la línea."""

from types import SimpleNamespace

from app.application.sales.quote_assist import clean_line_name, draft_quote, parse_quote_request


PHRASE = "le vendi cortes 5 por 20.000 , mantimiento a las maquinas a 320.000 y un gel a 10.000"


def test_spoken_sale_keeps_product_quantity_and_price():
    draft = parse_quote_request(PHRASE, [])
    names = [item["name"] for item in draft["items"]]
    assert names == ["Cortes", "Mantimiento a las maquinas", "Gel"]
    assert [item["qty"] for item in draft["items"]] == [5, 1, 1]
    assert [item["unit_price_cop"] for item in draft["items"]] == [20000, 320000, 10000]
    assert draft["client_name"] == ""
    assert all("vend" not in name.lower() for name in names)


def test_quantity_before_the_product_and_client_still_work():
    draft = parse_quote_request("Para Laura, 2 mantenimientos a 80.000", [])
    assert draft["client_name"] == "Laura"
    assert draft["items"][0]["name"] == "Mantenimientos"
    assert draft["items"][0]["qty"] == 2
    assert draft["items"][0]["unit_price_cop"] == 80000

    sold = parse_quote_request("le vendí 5 cortes a 20.000", [])
    assert sold["items"][0]["name"] == "Cortes"
    assert sold["items"][0]["qty"] == 5


def test_line_name_drops_the_sentence():
    assert clean_line_name("le vendi cortes 5") == "Cortes"
    assert clean_line_name("un gel") == "Gel"
    assert clean_line_name("Le vendí cortes") == "Cortes"


def test_model_can_fix_spelling_but_cannot_rename_the_sale(monkeypatch):
    def fake_model(text, products):
        return {
            "client_name": "Pedro",
            "items": [
                {"name": "Le vendi cortes 5", "qty": 9, "unit_price_cop": 20000, "detail": ""},
                {"name": "Mantenimiento a las maquinas", "qty": 1, "unit_price_cop": 320000, "detail": ""},
                {"name": "Shampoo", "qty": 1, "unit_price_cop": 10000, "detail": ""},
            ],
            "notes": "inventado",
        }

    monkeypatch.setattr("app.application.sales.quote_assist.draft_from_model", fake_model)
    draft = draft_quote(PHRASE, [])
    assert draft["client_name"] == ""
    assert draft["notes"] == ""
    assert draft["items"][0]["name"] == "Cortes"
    assert draft["items"][0]["qty"] == 5
    assert draft["items"][1]["name"] == "Mantenimiento a las maquinas"
    assert draft["items"][2]["name"] == "Gel"
    assert draft["items"][2]["unit_price_cop"] == 10000


def _catalog():
    return [
        SimpleNamespace(name="Golden Plus Deluxe", price_cop=185000, details="Referencia GP-DX"),
        SimpleNamespace(name="Golden Plus", price_cop=120000, details=""),
        SimpleNamespace(name="Kit 4500", price_cop=90000, details=""),
    ]


def test_inventory_name_code_and_price(monkeypatch):
    monkeypatch.setattr("app.application.sales.quote_assist.draft_from_model", lambda *_a, **_k: None)
    products = _catalog()

    full = parse_quote_request("cotiza 2 golden plus deluxe", products)
    assert full["items"][0]["name"] == "Golden Plus Deluxe"
    assert full["items"][0]["qty"] == 2
    assert full["items"][0]["unit_price_cop"] == 185000

    partial = parse_quote_request("el golden deluxe para Laura", [products[0]])
    assert partial["client_name"] == "Laura"
    assert partial["items"][0]["name"] == "Golden Plus Deluxe"
    assert partial["items"][0]["unit_price_cop"] == 185000

    coded = parse_quote_request("2 GP-DX", products)
    assert coded["items"][0]["name"] == "Golden Plus Deluxe"
    assert coded["items"][0]["qty"] == 2
    assert coded["items"][0]["unit_price_cop"] == 185000

    kit = parse_quote_request("un kit 4500", products)
    assert kit["items"][0]["name"] == "Kit 4500"
    assert kit["items"][0]["qty"] == 1
    assert kit["items"][0]["unit_price_cop"] == 90000

    custom = parse_quote_request("2 golden plus deluxe a 170.000", products)
    assert custom["items"][0]["name"] == "Golden Plus Deluxe"
    assert custom["items"][0]["unit_price_cop"] == 170000

    short = parse_quote_request("golden plus", products)
    assert short["items"][0]["name"] == "Golden Plus"
    assert short["items"][0]["unit_price_cop"] == 120000


def test_ambiguous_inventory_name_is_not_guessed():
    products = _catalog()
    try:
        parse_quote_request("cotiza un golden", products)
    except ValueError as exc:
        assert "precio" in str(exc).lower() or "inventario" in str(exc).lower()
    else:
        raise AssertionError("No debía elegir un Golden si hay dos")
