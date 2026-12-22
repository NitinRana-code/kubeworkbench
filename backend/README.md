# k8s-mcp-backend

Standalone Python backend project providing:
1. **Kubernetes Client API** (`k8s_mcp_backend/k8s_client.py`): Uses the official `kubernetes` Python client (`CoreV1Api`, `AppsV1Api`, `NetworkingV1Api`, `CustomObjectsApi`, `VersionApi`) to discover contexts from `KUBECONFIG` / `~/.kube/config` or in-cluster ServiceAccount, query topology/logs/metrics, and perform workload/pod operations. Falls back to an in-memory cluster store only when no kubeconfig or in-cluster ServiceAccount is present.
2. **External MCP Client Module** (`mcp_module/`): Pure Streamable HTTP MCP client (`client.py`, `orchestrator.py`, `router.py`) using the official Python `mcp` SDK to connect to your external MCP server (`MCP_SERVER_URL`, defaulting to `http://localhost:8000/mcp`), discover its tools dynamically, and route calls through Gemini Interactions API with operator confirmation popups.

## Running Standalone

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Start the HTTP API (Kubernetes Client API + External MCP Client API)
.venv/bin/uvicorn k8s_mcp_backend.api:app --host 0.0.0.0 --port 8001
```
