import pytest

from homefit import server


@pytest.fixture(autouse=True)
def fresh_memory_caches():
    """결과·경로·카카오 캐시는 프로세스 전체가 함께 쓴다. 테스트끼리 섞이지 않게 매번 비운다."""
    server.clear_caches()
    server.IN_FLIGHT.clear()
    yield
    server.clear_caches()
    server.IN_FLIGHT.clear()
