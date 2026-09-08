# Services

Business logic lives here, one module per bounded context. Routers stay thin:
they validate input, call a service, and shape the response.

- `auth_service.py`      - company registration, login, JWT issuing, role checks
- `consent_service.py`   - consent request creation, token verification, revocation
- `transfer_service.py`  - transfer requests, state machine, HR-system connectors
- `document_service.py`  - document metadata parsing/normalisation (no file storage)
- `audit_service.py`     - append-only audit trail for every consent/transfer event
