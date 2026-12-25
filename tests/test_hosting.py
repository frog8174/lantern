"""自架時不能出錯的事（docs/deploy.md）：安全的預設、上傳上限、猜密碼的限制、沒有外網也能用。"""
from __future__ import annotations

import os
import re
import subprocess
import sys

import pytest

from backend import auth, config, crypto, db, main
from tests.conftest import sse  # noqa: F401  （確保測試環境變數先載入）

FRONTEND = config.ROOT / "frontend"


def _python(code: str, **env) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if k not in ("AUTH_MODE", "ORT_DISABLE_TELEMETRY")}
    return subprocess.run([sys.executable, "-c", code], cwd=config.ROOT, env={**base, **env}, capture_output=True, text=True, encoding="utf-8")


def test_unset_auth_mode_needs_a_password_and_nothing_phones_home(tmp_path):
    r = _python("import os; from backend import config; print(config.AUTH_MODE, os.environ['ORT_DISABLE_TELEMETRY'])", DATA_DIR=str(tmp_path))
    assert r.stdout.split() == ["password", "1"], r.stderr


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="要靠 Unix 權限，而且不能是 root")
def test_unwritable_data_dir_says_what_to_do(tmp_path):
    (tmp_path / "pdfs").mkdir()
    tmp_path.chmod(0o500)
    r = _python("import backend.config", DATA_DIR=str(tmp_path), PYTHONUTF8="1")
    tmp_path.chmod(0o700)
    assert r.returncode == 1 and "chown" in r.stderr and "Traceback" not in r.stderr


def test_oversized_upload_is_refused(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_PDF_BYTES", 0)  # 上限剩表單的 1 MB
    big = b"%PDF-1.4\n" + b"x" * (1024 * 1024 + 1)
    r = client.post("/api/papers", files={"file": ("a.pdf", big)})
    assert r.status_code == 413 and "150 MB" in r.json()["detail"]
    # 沒寫長度、一段一段送的也一樣
    head = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n'
    r = client.post("/api/papers", content=iter([head, big, b"\r\n--b--\r\n"]), headers={"Content-Type": "multipart/form-data; boundary=b"})
    assert r.status_code == 413


def test_broken_pdf_is_explained_and_not_kept(client):
    before = set(main.PDF_DIR.iterdir())
    r = client.post("/api/papers", files={"file": ("a.pdf", b"%PDF-1.4\nnot really")})
    assert r.status_code == 400 and "打不開" in r.json()["detail"]
    assert set(main.PDF_DIR.iterdir()) == before


def test_guessing_passwords_is_slowed_down(monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(config, "AUTH_MODE", "password")
    monkeypatch.setattr(auth, "_login_fails", {})
    clock = [1000.0]
    monkeypatch.setattr(auth.time, "time", lambda: clock[0])
    db.create_password_user("guessme", "G", "", crypto.hash_password("right-password"))
    c = TestClient(main.app)
    login = lambda pw: c.post("/api/auth/login", json={"username": "guessme", "password": pw})  # noqa: E731
    assert [login("wrong").status_code for _ in range(5)] == [401] * 5
    r = login("right-password")
    assert r.status_code == 429 and "15 分鐘" in r.json()["detail"] and int(r.headers["retry-after"]) > 0
    assert auth.login_wait("someone-else", "testclient") == 0
    clock[0] += auth.LOGIN_WINDOW + 1
    assert login("right-password").status_code == 200
    # 每次都換 IP：合計 30 次後一樣要等
    for i in range(30):
        assert auth.login_wait("guessme", f"10.0.0.{i}") == 0
        auth.login_failed("guessme", f"10.0.0.{i}")
    assert auth.login_wait("guessme", "10.0.1.1") > 0


def test_frontend_runs_without_the_internet():
    for page in (FRONTEND / "index.html", FRONTEND / "console" / "index.html"):
        html = page.read_text(encoding="utf-8")
        assert not re.findall(r'<script[^>]*\ssrc="https?:|<link[^>]*rel="stylesheet"[^>]*href="https?:', html), page
        for ref in re.findall(r'(?:src|href)="((?:\.\./)?[\w./-]+\.(?:js|css))"', html):
            assert (page.parent / ref).is_file(), ref
    app_js = (FRONTEND / "app.js").read_text(encoding="utf-8")
    for ref in re.findall(r'(?:import\("\./|workerSrc = ")(vendor/[\w./-]+)"', app_js):
        assert (FRONTEND / ref).is_file(), ref
    css = (FRONTEND / "vendor/katex/katex.min.css").read_text(encoding="utf-8")
    assert all((FRONTEND / "vendor/katex" / u).is_file() for u in re.findall(r"url\(([^)]+)\)", css))
    assert "script-src 'self';" in main._CSP


def test_text_is_compressed_but_streams_and_pdfs_are_not(client, papers, monkeypatch):
    gz = {"Accept-Encoding": "gzip"}
    r = client.get("/app.js", headers=gz)
    assert r.headers["content-encoding"] == "gzip" and int(r.headers["content-length"] if "content-length" in r.headers else 0) < (FRONTEND / "app.js").stat().st_size / 2
    assert r.content == (FRONTEND / "app.js").read_bytes()
    assert client.get("/app.js", headers={**gz, "If-None-Match": r.headers["etag"]}).status_code == 304  # 沒改就不重傳
    pdf = f"/api/papers/{papers['numeric']['id']}/pdf"
    assert "content-encoding" not in client.get(pdf, headers=gz).headers
    part = client.get(pdf, headers={**gz, "Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100 and "content-encoding" not in part.headers
    monkeypatch.setattr(config, "LLM_MOCK", True)
    with client.stream("POST", f"/api/papers/{papers['numeric']['id']}/chat", json={"question": "hi"}, headers=gz) as s:
        assert s.headers["content-type"].startswith("text/event-stream") and "content-encoding" not in s.headers  # 壓了字就不會一個一個出來


def test_api_docs_are_not_public_and_missing_pages_look_like_ours(client):
    for path in ("/docs", "/redoc", "/openapi.json", "/no/such/page"):
        r = client.get(path)
        assert r.status_code == 404 and "這一頁是空的" in r.text and r.headers["content-security-policy"]
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json() == {"detail": "Not Found"}
    html = (FRONTEND / "404.html").read_text(encoding="utf-8")
    assert not re.search(r'(?:src|href)="(?!/|https://)', html)  # 網址有好幾層時，相對路徑會找不到


def test_every_file_names_the_same_version():
    """docker compose 照這裡的版號下載現成的映像：漏改一個，大家就停在舊版。"""
    read = lambda f: (config.ROOT / f).read_text(encoding="utf-8")  # noqa: E731
    want = re.search(r'^version = "(.+)"', read("pyproject.toml"), re.M)[1]
    for f, where in {
        "backend/config.py": r'"APP_VERSION", "([^"]+)"', "docker-compose.yml": r"ghcr\.io/frog8174/lantern:(\S+)", "CHANGELOG.md": r"\A.*?\n## \[(\d[^\]]*)\]",
        "deploy/k8s/configmap.yaml": r'APP_VERSION: "([^"]+)"', "deploy/k8s/kustomization.yaml": r'newTag: "([^"]+)"', "docs/deploy.md": r"REGISTRY/lantern:(\S+)",
        ".github/ISSUE_TEMPLATE/bug_report.yml": r"placeholder: v(\S+)",
    }.items():
        assert set(re.findall(where, read(f), re.S)) == {want}, f
