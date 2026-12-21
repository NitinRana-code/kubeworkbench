# KubeContext

Frontend (`./frontend`) and Python Kubernetes/MCP backend (`./backend`) run as two separate services.

## Run Locally

### 1. Start the Backend (`./backend`)

**Prerequisites:** Python 3.10+

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn k8s_mcp_backend.api:app --host 0.0.0.0 --port 8001
```

Set `GEMINI_API_KEY` (and optional `KUBECONFIG`) in `backend/.env` if using Gemini MCP chat or a custom kubeconfig path.

### 2. Start the Frontend (root)

**Prerequisites:** Node.js 18+

```bash
npm install
npm run dev
```

The frontend runs on `http://localhost:3000` and proxies `/api/*` HTTP and WebSocket traffic to `BACKEND_URL` (default `http://127.0.0.1:8001`).