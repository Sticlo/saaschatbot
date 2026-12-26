from app.application.monitoring.health_watchdog import memory_problems


def test_memory_problems_flags_low_ram_swap_and_redis_ceiling():
    problems = memory_problems(
        {"MemAvailable": 100 * 1024, "SwapTotal": 2 * 1024 * 1024, "SwapFree": 1024 * 1024},
        {"used_memory": 700 * 1024 * 1024, "maxmemory": 768 * 1024 * 1024},
    )
    assert any(item.startswith("RAM libre") for item in problems)
    assert any(item.startswith("Swap en uso") for item in problems)
    assert any(item.startswith("Redis usa") for item in problems)


def test_memory_problems_quiet_when_there_is_headroom():
    assert memory_problems(
        {"MemAvailable": 900 * 1024, "SwapTotal": 2 * 1024 * 1024, "SwapFree": 2 * 1024 * 1024},
        {"used_memory": 200 * 1024 * 1024, "maxmemory": 768 * 1024 * 1024},
    ) == []


def test_stable_swap_with_free_ram_is_not_an_alert():
    # Caso real del 25 de diciembre: 461 MB de swap y más de 1,5 GB disponibles.
    assert memory_problems(
        {
            "MemAvailable": 1542 * 1024,
            "SwapTotal": 2047 * 1024,
            "SwapFree": (2047 - 461) * 1024,
        },
        {"used_memory": 401 * 1024 * 1024, "maxmemory": 896 * 1024 * 1024},
    ) == []


def test_swap_alerts_when_available_ram_is_also_tight():
    problems = memory_problems(
        {
            "MemAvailable": 500 * 1024,
            "SwapTotal": 2047 * 1024,
            "SwapFree": (2047 - 461) * 1024,
        },
        {"used_memory": 200 * 1024 * 1024, "maxmemory": 896 * 1024 * 1024},
    )
    assert any(item.startswith("Swap en uso") for item in problems)
    assert not any(item.startswith("RAM libre") for item in problems)
