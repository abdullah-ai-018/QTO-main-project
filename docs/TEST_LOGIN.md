# Temporary testing login

The branded `/login` screen replaces the browser Basic Auth prompt after the deployment's Nginx configuration is
updated. It uses the existing logo, a local compressed construction background and black/white/yellow styling.
The Python API still acts as its existing owner account; there are no new users, roles or account tables.

Set these **frontend runtime** variables in the server's private environment, not in Git or NEXT_PUBLIC variables:

```dotenv
TEST_LOGIN_ENABLED=true
TEST_LOGIN_USERNAME=<existing testing username>
TEST_LOGIN_PASSWORD=<existing testing password>
TEST_LOGIN_SECRET=<random secret with at least 32 characters>
```

The username/password are deliberately sent to the login form for the requested prefill. Anyone who can open the
login page can retrieve them; this is convenient testing access, not private-user authentication. The signing secret
stays server-side. Changing the username, password or signing secret invalidates previously issued cookies.
Cookies expire after eight hours. Sign out clears the current browser cookie; it does not revoke a copied cookie.
Do not reuse this prefilled password for an actual private account.

Docker Compose passes these variables to the frontend at runtime. Defaults keep the gate disabled for existing
installations until explicitly enabled. An enabled gate with missing credentials/secret refuses login.

## Replace Nginx Basic Auth

First review the actual deployed server block; it is not stored in this repository. Preserve the existing domain,
TLS, upload limits and timeouts. Build the deployed frontend with `NEXT_PUBLIC_API_URL=/api` so requests,
thumbnails, image downloads and uploads use the same origin and cookie.

The following locations illustrate the change for frontend/backend listening on local ports 3000/8000. Remove
inherited `auth_basic` protection for this virtual host **only when** the testing gate and API check are configured.
There must be no alternate public backend address that bypasses the API check.

```nginx
# Inside the existing HTTPS server block:
auth_basic off;

location = /_qto_access {
    internal;
    proxy_pass http://127.0.0.1:3000/api/test-access;
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
    proxy_set_header Host $http_host;
    proxy_set_header Cookie $http_cookie;
    proxy_set_header X-Forwarded-Proto $scheme;
}

location = /api/test-access {
    proxy_pass http://127.0.0.1:3000/api/test-access;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    add_header Cache-Control "no-store" always;
}

location /api/ {
    auth_request /_qto_access;
    # Trailing slash strips /api/ before forwarding to the unchanged Python API.
    proxy_pass http://127.0.0.1:8000/;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    # Preserve the deployment's existing PDF upload size and long-request timeout settings.
}

location / {
    proxy_pass http://127.0.0.1:3000;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

Nginx needs the `http_auth_request` module. Keep login attempts rate-limited at the reverse proxy. The access-check
endpoint returns ordinary 401 responses without a `WWW-Authenticate` header, so it does not trigger browser popups.
Only the login screen/assets and access endpoint are public; known workspace pages are guarded by Next.js proxy.

Verify `nginx -t` before reload. Check anonymous UI redirects, anonymous `/api/projects` refusal, correct/wrong login,
direct sheet links, refresh, logout, eight-hour expiry and the existing uploads, viewer, assistant and exports. Keep
the old server configuration available for rollback. Do not remove Basic Auth before validating this handover.
