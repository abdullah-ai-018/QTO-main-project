"""Browser login lives in an HttpOnly cookie, not in page storage (Task 4). Runs in the backend container."""
import http.client
import json
import uuid

from app.core.auth import SESSION_COOKIE


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def req(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("localhost", 8000, timeout=20)
    h = {"Content-Type": "application/json", **(headers or {})}
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
    r = c.getresponse()
    data = r.read()
    return r.status, r.getheader("set-cookie") or "", json.loads(data) if data else None


email = f"c{uuid.uuid4().hex[:10]}@example.com"
s, cookie, body = req("POST", "/auth/register", {"email": email, "password": "testpass123", "company": "Cookie Co"})
check(s == 201 and cookie.startswith(f"{SESSION_COOKIE}="), "register sets the session cookie")
attrs = cookie.lower()
check("httponly" in attrs and "samesite=lax" in attrs and "path=/" in attrs, f"cookie is HttpOnly, SameSite=Lax ({attrs.split(';', 1)[1].strip()})")
jar = {"Cookie": cookie.split(";", 1)[0]}

s, _, me = req("GET", "/auth/me", headers=jar)
check(s == 200 and me["email"] == email, "the cookie alone signs the browser in")
s, _, p = req("POST", "/projects", {"name": "Cookie test"}, {**jar, "Origin": "http://localhost:3000"})
check(s == 201, "a change from our own front end is accepted")
s, _, _ = req("POST", "/projects", {"name": "Forged"}, {**jar, "Origin": "https://evil.example"})
check(s == 403, "the same change from another site is refused")
s, _, _ = req("GET", "/projects", headers={**jar, "Origin": "https://evil.example"})
check(s == 200, "reads are not blocked by the origin check (CORS keeps their answers from other sites)")
s, _, _ = req("GET", "/auth/me", headers={"Cookie": f"{SESSION_COOKIE}=not-a-token"})
check(s == 401, "a forged cookie is refused")
s, _, _ = req("GET", "/auth/me", headers={"Authorization": f"Bearer {body['token']}"})
check(s == 200, "scripts can still use the Bearer header")

s, cleared, _ = req("POST", "/auth/logout", headers=jar)
check(s == 204 and cleared.startswith(f'{SESSION_COOKIE}=""') and "max-age=0" in cleared.lower(), "logout clears the cookie")
s, cookie, _ = req("POST", "/auth/login", {"email": email, "password": "wrong-pass"})
check(s == 401 and not cookie, "a failed login sets no cookie")
s, _, _ = req("DELETE", f"/projects/{p['id']}", headers={"Authorization": f"Bearer {body['token']}"})
print("ALL SESSION COOKIE TESTS PASSED")
