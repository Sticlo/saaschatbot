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
