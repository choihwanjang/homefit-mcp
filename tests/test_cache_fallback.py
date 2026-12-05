"""캐시 파일 자리에 쓸 수 없는 호스팅 환경에서도 검색이 멈추지 않는지."""
import sqlite3
from pathlib import Path

from homefit import cache as cache_module
from homefit.cache import PublicCache


def test_falls_back_to_temp_dir_when_path_is_not_writable(tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    real_mkdir = Path.mkdir

    def mkdir(self, *args, **kwargs):
        if blocked in self.parents or self == blocked:
            raise PermissionError("read-only")
        return real_mkdir(self, *args, **kwargs)
    monkeypatch.setattr(Path, "mkdir", mkdir)
    monkeypatch.setattr(cache_module.tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    cache = PublicCache(blocked / "sub" / "p.sqlite3")
    cache.put("ns", {"a": 1}, {"v": 2}, ttl=60)
    assert cache.get("ns", {"a": 1}) == {"v": 2}
    assert cache_module.STORAGE["mode"] == "temp"


def test_falls_back_to_memory_when_nothing_is_writable(tmp_path, monkeypatch):
    def deny(self, *args, **kwargs):
        raise PermissionError("read-only")
    monkeypatch.setattr(Path, "mkdir", deny)
    first = PublicCache(tmp_path / "x" / "p.sqlite3")
    first.put("ns", {"a": 1}, {"v": 3}, ttl=60)
    second = PublicCache(tmp_path / "x" / "p.sqlite3")   # 다음 검색도 같은 메모리 캐시를 본다
    assert second.get("ns", {"a": 1}) == {"v": 3}
    assert cache_module.STORAGE["mode"] == "memory"
    assert isinstance(first.connect(), sqlite3.Connection)
