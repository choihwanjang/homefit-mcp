import pytest

from homefit import schoolinfo, server


@pytest.fixture(autouse=True)
def fresh_memory_caches():
    """결과·경로·카카오 캐시는 프로세스 전체가 함께 쓴다. 테스트끼리 섞이지 않게 매번 비운다."""
    server.clear_caches()
    server.IN_FLIGHT.clear()
    schoolinfo.reset_runtime_state()   # 학교알리미 차단·'올해 공시 전' 기억도 프로세스 전체가 공유한다
    yield
    server.clear_caches()
    server.IN_FLIGHT.clear()
    schoolinfo.reset_runtime_state()


@pytest.fixture(autouse=True)
def zone_data_is_opt_in(monkeypatch, tmp_path_factory):
    """가공한 통학구역 자료(src/homefit/data/school_zones.sqlite3)가 저장소에 있어도 테스트는 그 파일에 기대지 않는다.
    통학구역을 쓰는 테스트는 합성 자료를 만들어 HOMEFIT_SCHOOL_ZONES_PATH를 직접 바꾼다."""
    monkeypatch.setenv("HOMEFIT_SCHOOL_ZONES_PATH", str(tmp_path_factory.getbasetemp() / "no_school_zones.sqlite3"))
    from homefit import schools
    schools.reset_for_tests()
    yield
    schools.reset_for_tests()
