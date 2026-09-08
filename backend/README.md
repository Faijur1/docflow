# DocFlow - Backend

Secure employee document transfer between employers. The service is a
connector/API bridge: it stores transfer metadata, consent records, and audit
logs - never the documents themselves.

## Local setup

```bash
cd backend
python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # macOS / Linux
pip install -r requirements.txt

cp .env.example .env           # then fill in real values
uvicorn app.main:app --reload
```

Check it works:

```bash
curl http://127.0.0.1:8000/api/v1/health
```

Interactive docs (non-production only): http://127.0.0.1:8000/docs
