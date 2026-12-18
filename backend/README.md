# k8s-mcp-backend

Standalone Python backend project providing:
1. **Kubernetes Client API** (`k8s_mcp_backend/k8s_client.py`): Uses the official `kubernetes` Python client (`CoreV1Api`, `AppsV1Api`, `NetworkingV1Api`, `CustomObjectsApi`, `VersionApi`) to discover contexts from `KUBECONFIG` / `~/.kube/config` or in-cluster ServiceAccount, query topology/logs/metrics, and perform workload/pod operations. Falls back to an in-memory cluster store only when no kubeconfig or in-cluster ServiceAccount is present.
2. **Kubernetes MCP Server** (`k8s_mcp_backend/mcp_server.py` & `mcp_orchestrator.py`): Official Python `mcp` SDK (`MCPServer("kubernetes-mcp-server")`) tool server plus Gemini Interactions API (`google-genai`) chat & explicit operator-elicitation orchestrator.

## Running Standalone

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Start the HTTP API (Kubernetes Client API + MCP Chat API)
.venv/bin/uvicorn k8s_mcp_backend.api:app --host 0.0.0.0 --port 8001

# Or run the standalone MCP Protocol server (stdio)
.venv/bin/python -m k8s_mcp_backend.mcp_server
```
