# Self-hosted Swagger UI assets

These files are vendored deliberately. The API's Content-Security-Policy is
`default-src 'none'`, which blocks the public CDN that FastAPI's built-in docs
route uses - the symptom is a blank white page, because the HTML loads and every
asset is refused.

Allowlisting the CDN in the CSP would have been the smaller change, and the
wrong one: it grants a third party script execution on the API's own origin.

## Restoring or upgrading

```bash
VER=5.18.2
curl -o swagger-ui-bundle.js https://cdn.jsdelivr.net/npm/swagger-ui-dist@$VER/swagger-ui-bundle.js
curl -o swagger-ui.css       https://cdn.jsdelivr.net/npm/swagger-ui-dist@$VER/swagger-ui.css
```

The docs route is only mounted when ENVIRONMENT is not `production`, so these
assets are never served from a production deployment.
