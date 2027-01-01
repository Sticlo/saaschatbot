"""Una regla con fecha deja de aplicar al día siguiente."""
from datetime import date, datetime
from uuid import uuid4

from app.application.ai.ai_conversation_service import promotions_and_season_block
from app.application.ai.seasonal_rules import (
    active_seasonal_rules,
    looks_temporary,
    temporary_change_problem,
)
from app.application.appointments.appointment_service import BOGOTA
from app.domain.entities import TenantProfile

DECEMBER = "2026-12-15 a 2027-01-06 | En estas fechas solo ofrece el paquete de año nuevo."
USUAL = "Domingos no hay check-in después de las 6."


def test_dated_rule_is_hidden_after_it_ends():
    text = f"{USUAL}\n{DECEMBER}"
    during = active_seasonal_rules(text, date(2026, 12, 28))
    after = active_seasonal_rules(text, date(2027, 1, 7))
    spoken = "Del 15 de diciembre de 2026 al 6 de enero de 2027: En estas fechas solo ofrece el paquete de año nuevo."
    assert spoken in during
    assert USUAL in during
    assert "paquete de año nuevo" not in after
    assert USUAL in after
    assert spoken in active_seasonal_rules(f"{USUAL}\n{spoken}", date(2026, 12, 28))


def test_ai_does_not_see_an_expired_season():
    profile = TenantProfile(tenant_id=uuid4(), seasonal_rules=f"{USUAL}\n{DECEMBER}")
    january = datetime(2027, 1, 10, 10, 0, tzinfo=BOGOTA)
    block = promotions_and_season_block(profile, now=january)
    assert "paquete de año nuevo" not in block
    assert USUAL in block


def test_temporary_request_cannot_overwrite_the_usual_rule():
    assert looks_temporary("En diciembre solo ofrece el paquete de año nuevo")
    assert not looks_temporary("No hables de Booking")
    assert not looks_temporary("Desde ahora no confirmes hasta que pague")
    assert not looks_temporary("El 1 de enero cambian los precios")
    assert not looks_temporary("Desde el 1 de enero la sencilla queda en 59999")
    lasting = temporary_change_problem(
        "El 1 de enero cambian los precios: la sencilla queda en 59999",
        current_season=USUAL,
        fields={"price_range": "Sencilla $59.999"},
        answers=[],
        products=[{"name": "Habitación Sencilla", "price_cop": 59999}],
    )
    assert lasting == ""
    problem = temporary_change_problem(
        "Hasta el 6 de enero solo ofrece el paquete de año nuevo",
        current_season=USUAL,
        fields={"restrictions": "No ofrezcas el paquete normal."},
        answers=[],
        products=[],
    )
    assert "temporada" in problem
    ok = temporary_change_problem(
        "Hasta el 6 de enero solo ofrece el paquete de año nuevo",
        current_season=USUAL,
        fields={"seasonal_rules": f"{USUAL}\n{DECEMBER}"},
        answers=[],
        products=[],
    )
    assert ok == ""
