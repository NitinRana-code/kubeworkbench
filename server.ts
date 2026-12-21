import 'dotenv/config';
import { spawn, type ChildProcess } from 'child_process';
import express from 'express';
import fs from 'fs';
import http from 'http';
import https from 'https';
import net from 'net';
import path from 'path';
import tls from 'tls';
import { createServer as createViteServer } from 'vite';

const PORT = Number(process.env.PORT || 3000);
const AUTO_START_BACKEND =
  process.env.AUTO_START_BACKEND === 'true' ||
  Boolean(process.env.APPLET_ID || process.env.K_SERVICE);

let pythonProc: ChildProcess | null = null;
let backendReady = !AUTO_START_BACKEND;
let backendError: string | null = null;

function resolveBackendTarget(): {
  host: string;
  port: number;
  isHttps: boolean;
  displayUrl: string;
} {
  const rawUrl = process.env.BACKEND_URL?.trim();
  if (rawUrl) {
    const parsed = new URL(rawUrl);
    const isHttps = parsed.protocol === 'https:';
    const port = parsed.port ? Number(parsed.port) : isHttps ? 443 : 80;
    return {
      host: parsed.hostname,
      port,
      isHttps,
      displayUrl: parsed.origin,
    };
  }

  const host = process.env.PYTHON_BACKEND_HOST?.trim() || '127.0.0.1';
  const port = Number(process.env.PYTHON_BACKEND_PORT || 8001);
  const parsed = new URL(`http://${host}:${port}`);
  return {
    host,
    port,
    isHttps: false,
    displayUrl: parsed.origin,
  };
}

function runCommand(cmd: string, args: string[], cwd = process.cwd()): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, {
      cwd,
      env: process.env,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stderrBuf = '';
    child.stdout?.on('data', (chunk: Buffer) => {
      process.stdout.write(`[python-setup] ${chunk.toString()}`);
    });
    child.stderr?.on('data', (chunk: Buffer) => {
      const text = chunk.toString();
      stderrBuf += text;
      process.stderr.write(`[python-setup] ${text}`);
    });
    child.on('error', reject);
    child.on('exit', (code) => {
      if (code === 0) resolve();
      else reject(new Error(`${cmd} ${args.join(' ')} exited with code ${code}: ${stderrBuf.slice(-400)}`));
    });
  });
}

async function checkPythonDeps(pythonBin: string): Promise<boolean> {
  if (!fs.existsSync(pythonBin) && pythonBin.includes(path.sep)) {
    return false;
  }
  try {
    await runCommand(pythonBin, [
      '-c',
      'import fastapi, uvicorn, kubernetes, mcp, google.genai',
    ]);
    return true;
  } catch {
    return false;
  }
}

async function ensurePythonEnvironment(): Promise<string> {
  const customPython = process.env.PYTHON_BIN;
  if (customPython && (await checkPythonDeps(customPython))) {
    return customPython;
  }

  const venvDir = path.resolve(process.cwd(), '.venv');
  const venvPython = path.resolve(venvDir, 'bin', 'python');
  if (await checkPythonDeps(venvPython)) {
    return venvPython;
  }

  if (await checkPythonDeps('python3')) {
    return 'python3';
  }

  console.log('[k8s-mcp-backend] Bootstrapping Python .venv for AI Studio preview...');
  const reqPath = path.resolve(process.cwd(), 'backend', 'requirements.txt');

  if (!fs.existsSync(venvPython)) {
    await runCommand('python3', ['-m', 'venv', venvDir, '--without-pip']);
  }

  const pipBin = path.resolve(venvDir, 'bin', 'pip');
  if (!fs.existsSync(pipBin)) {
    const getPipTmp = '/tmp/get-pip-kubecontext.py';
    await runCommand('curl', ['-sSfL', 'https://bootstrap.pypa.io/get-pip.py', '-o', getPipTmp]);
    await runCommand(venvPython, [getPipTmp]);
    fs.rmSync(getPipTmp, { force: true });
  }

  await runCommand(pipBin, ['install', '--no-cache-dir', '-r', reqPath]);
  return venvPython;
}

async function isPythonHealthy(host: string, port: number): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    const req = http.get(
      { host, port, path: '/api/health', timeout: 1000 },
      (res) => {
        res.resume();
        resolve(res.statusCode === 200);
      }
    );
    req.on('error', () => resolve(false));
    req.on('timeout', () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function waitForPythonHealth(host: string, port: number, timeoutMs = 20000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await isPythonHealthy(host, port)) {
      backendReady = true;
      backendError = null;
      return;
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`k8s-mcp-backend did not respond on ${host}:${port} within ${timeoutMs}ms`);
}

async function launchPythonBackendForPreview(host: string, port: number): Promise<void> {
  try {
    if (await isPythonHealthy(host, port)) {
      backendReady = true;
      backendError = null;
      console.log(`k8s-mcp-backend already active on http://${host}:${port}`);
      return;
    }

    const pythonBin = await ensurePythonEnvironment();
    const backendDir = path.resolve(process.cwd(), 'backend');

    const child = spawn(
      pythonBin,
      ['-m', 'uvicorn', 'k8s_mcp_backend.api:app', '--host', host, '--port', String(port)],
      {
        cwd: backendDir,
        env: { ...process.env, PYTHONPATH: backendDir },
        stdio: ['ignore', 'pipe', 'pipe'],
      }
    );
    pythonProc = child;

    child.stdout?.on('data', (chunk: Buffer) => {
      process.stdout.write(`[k8s-mcp-backend] ${chunk.toString()}`);
    });
    child.stderr?.on('data', (chunk: Buffer) => {
      process.stderr.write(`[k8s-mcp-backend] ${chunk.toString()}`);
    });

    child.on('exit', (code, signal) => {
      if (pythonProc === child) {
        pythonProc = null;
        backendReady = false;
      }
      if (signal !== 'SIGTERM' && signal !== 'SIGINT') {
        backendError = `k8s-mcp-backend exited unexpectedly (code=${code}, signal=${signal})`;
        console.error(`[k8s-mcp-backend] ${backendError}`);
      }
    });

    await waitForPythonHealth(host, port);
    console.log(`k8s-mcp-backend ready on http://${host}:${port}`);
  } catch (err: unknown) {
    backendReady = false;
    backendError = err instanceof Error ? err.message : 'Failed to start k8s-mcp-backend';
    console.error('[k8s-mcp-backend] Startup error:', backendError);
  }
}

async function startServer() {
  const backend = resolveBackendTarget();

  if (AUTO_START_BACKEND) {
    const cleanup = () => {
      if (pythonProc && !pythonProc.killed) {
        pythonProc.kill('SIGTERM');
      }
    };
    process.on('SIGINT', () => {
      cleanup();
      process.exit(0);
    });
    process.on('SIGTERM', () => {
      cleanup();
      process.exit(0);
    });
    process.on('exit', cleanup);
  }

  // Only start Python automatically inside AI Studio / Cloud Run (or when AUTO_START_BACKEND=true).
  // On local machines, frontend and backend remain completely separate.
  const backendStartupPromise = AUTO_START_BACKEND
    ? launchPythonBackendForPreview(backend.host, backend.port)
    : Promise.resolve();

  const app = express();

  // Reverse proxy all /api/* requests to the Python backend
  app.use('/api', async (req, res) => {
    if (AUTO_START_BACKEND && !backendReady) {
      const waitDeadline = Date.now() + 3000;
      while (!backendReady && !backendError && Date.now() < waitDeadline) {
        await new Promise((r) => setTimeout(r, 150));
      }
      if (!backendReady) {
        res.status(503).json({
          error: backendError || 'Python k8s-mcp-backend is initializing. Please retry in a moment.',
        });
        return;
      }
    }

    const transport = backend.isHttps ? https : http;
    const isMcpRoute = req.originalUrl.startsWith('/api/mcp');
    const proxyTimeoutMs = isMcpRoute ? 60000 : 20000;

    const proxyReq = transport.request(
      {
        host: backend.host,
        port: backend.port,
        path: req.originalUrl,
        method: req.method,
        headers: {
          ...req.headers,
          host: `${backend.host}:${backend.port}`,
        },
      },
      (proxyRes) => {
        res.writeHead(proxyRes.statusCode || 502, proxyRes.headers);
        proxyRes.pipe(res, { end: true });
      }
    );

    proxyReq.setTimeout(proxyTimeoutMs, () => {
      proxyReq.destroy(new Error(`Upstream timeout after ${proxyTimeoutMs}ms`));
      if (!res.headersSent) {
        res.status(504).json({
          error: `Backend API timed out at ${backend.displayUrl} after ${proxyTimeoutMs}ms.`,
        });
      } else if (!res.writableEnded) {
        res.end();
      }
    });

    proxyReq.on('error', (err) => {
      if (!res.headersSent && !res.writableEnded) {
        res.status(502).json({
          error: `Backend API unreachable at ${backend.displayUrl} (${err.message}). Start the backend separately from ./backend.`,
        });
      }
    });

    const abortUpstream = () => {
      if (!proxyReq.destroyed) {
        proxyReq.destroy();
      }
    };
    req.on('error', abortUpstream);
    req.on('aborted', abortUpstream);
    res.on('close', () => {
      if (!res.writableEnded) {
        abortUpstream();
      }
    });

    req.pipe(proxyReq, { end: true });
  });

  // Vite middleware for dev or static dist for production
  if (process.env.NODE_ENV !== 'production') {
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  } else {
    const distPath = path.resolve(process.cwd(), 'dist');
    app.use(express.static(distPath));
    app.get('*', (_req, res) => {
      res.sendFile(path.join(distPath, 'index.html'));
    });
  }

  const server = app.listen(PORT, '0.0.0.0', () => {
    console.log(
      AUTO_START_BACKEND
        ? `KubeContext frontend listening on http://0.0.0.0:${PORT} -> managed backend ${backend.displayUrl}`
        : `KubeContext frontend listening on http://0.0.0.0:${PORT} (proxying /api/* -> ${backend.displayUrl}; start backend separately from ./backend)`
    );
  });

  // Tunnel WebSocket upgrades on /api/* directly to the backend
  server.on('upgrade', async (req, socket, head) => {
    const reqUrl = req.url || '';
    if (!reqUrl.startsWith('/api/')) {
      socket.destroy();
      return;
    }

    if (AUTO_START_BACKEND && !backendReady) {
      const waitDeadline = Date.now() + 5000;
      while (!backendReady && !backendError && Date.now() < waitDeadline) {
        await new Promise((r) => setTimeout(r, 150));
      }
      if (!backendReady) {
        socket.write('HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n');
        socket.destroy();
        return;
      }
    }

    const onConnected = (upstream: net.Socket) => {
      const headerLines = [`${req.method || 'GET'} ${reqUrl} HTTP/${req.httpVersion || '1.1'}`];
      for (let i = 0; i < req.rawHeaders.length; i += 2) {
        const key = req.rawHeaders[i];
        const val = req.rawHeaders[i + 1];
        if (key.toLowerCase() === 'host') {
          headerLines.push(`${key}: ${backend.host}:${backend.port}`);
        } else {
          headerLines.push(`${key}: ${val}`);
        }
      }
      upstream.write(`${headerLines.join('\r\n')}\r\n\r\n`);
      if (head && head.length > 0) {
        upstream.write(head);
      }
      upstream.pipe(socket);
      socket.pipe(upstream);
    };

    const upstream: net.Socket = backend.isHttps
      ? tls.connect({ host: backend.host, port: backend.port, servername: backend.host }, () =>
          onConnected(upstream)
        )
      : net.connect(backend.port, backend.host, () => onConnected(upstream));

    const teardown = () => {
      if (!socket.destroyed) socket.destroy();
      if (!upstream.destroyed) upstream.destroy();
    };
    upstream.on('error', () => {
      if (!socket.destroyed) {
        socket.write('HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n');
      }
      teardown();
    });
    upstream.on('close', teardown);
    socket.on('error', teardown);
    socket.on('close', teardown);
  });

  await backendStartupPromise;
}

startServer().catch((err) => {
  console.error('Failed to start KubeContext frontend server:', err);
  process.exit(1);
});
