import 'dotenv/config';
import { spawn, type ChildProcess } from 'child_process';
import express from 'express';
import fs from 'fs';
import http from 'http';
import net from 'net';
import path from 'path';
import { createServer as createViteServer } from 'vite';

const PORT = 3000;
const PYTHON_HOST = '127.0.0.1';
const PYTHON_PORT = Number(process.env.PYTHON_BACKEND_PORT || 8001);

let pythonProc: ChildProcess | null = null;
let backendReady = false;
let backendError: string | null = null;

function getVenvPythonPath(): string {
  return path.resolve(process.cwd(), '.venv', 'bin', 'python');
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

  const venvPython = getVenvPythonPath();
  if (await checkPythonDeps(venvPython)) {
    return venvPython;
  }

  if (await checkPythonDeps('python3')) {
    return 'python3';
  }

  console.log('[k8s-mcp-backend] Bootstrapping Python .venv and dependencies...');
  const venvDir = path.resolve(process.cwd(), '.venv');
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

async function isPythonHealthy(): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    const req = http.get(
      {
        host: PYTHON_HOST,
        port: PYTHON_PORT,
        path: '/api/health',
        timeout: 1000,
      },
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

async function waitForPythonHealth(timeoutMs = 20000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await isPythonHealthy()) {
      backendReady = true;
      backendError = null;
      return;
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`k8s-mcp-backend did not respond on ${PYTHON_HOST}:${PYTHON_PORT} within ${timeoutMs}ms`);
}

async function launchPythonBackend(): Promise<void> {
  try {
    // If already running from a prior instance on the same port, reuse it cleanly
    if (await isPythonHealthy()) {
      backendReady = true;
      backendError = null;
      console.log(`k8s-mcp-backend already active on http://${PYTHON_HOST}:${PYTHON_PORT}`);
      return;
    }

    const pythonBin = await ensurePythonEnvironment();
    const backendDir = path.resolve(process.cwd(), 'backend');

    const child = spawn(
      pythonBin,
      ['-m', 'uvicorn', 'k8s_mcp_backend.api:app', '--host', PYTHON_HOST, '--port', String(PYTHON_PORT)],
      {
        cwd: backendDir,
        env: {
          ...process.env,
          PYTHONPATH: backendDir,
        },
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

    await waitForPythonHealth();
    console.log(`k8s-mcp-backend ready on http://${PYTHON_HOST}:${PYTHON_PORT}`);
  } catch (err: unknown) {
    backendReady = false;
    backendError = err instanceof Error ? err.message : 'Failed to start k8s-mcp-backend';
    console.error('[k8s-mcp-backend] Startup error:', backendError);
  }
}

async function startServer() {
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

  // Kick off Python backend startup immediately without blocking port 3000 binding
  const backendStartupPromise = launchPythonBackend();

  const app = express();

  // Reverse proxy all /api/* requests to the standalone k8s-mcp-backend project
  app.use('/api', async (req, res) => {
    if (!backendReady) {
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

    const targetPath = req.originalUrl;
    const proxyReq = http.request(
      {
        host: PYTHON_HOST,
        port: PYTHON_PORT,
        path: targetPath,
        method: req.method,
        headers: {
          ...req.headers,
          host: `${PYTHON_HOST}:${PYTHON_PORT}`,
        },
      },
      (proxyRes) => {
        res.writeHead(proxyRes.statusCode || 502, proxyRes.headers);
        proxyRes.pipe(res, { end: true });
      }
    );

    proxyReq.on('error', (err) => {
      console.error('[API Proxy Error]', err.message);
      if (!res.headersSent) {
        res.status(502).json({ error: `k8s-mcp-backend unreachable: ${err.message}` });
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
    console.log(`KubeContext web host listening on http://0.0.0.0:${PORT} -> k8s-mcp-backend :${PYTHON_PORT}`);
  });

  // Tunnel WebSocket upgrades on /api/* directly to the Python FastAPI backend
  server.on('upgrade', async (req, socket, head) => {
    const reqUrl = req.url || '';
    if (!reqUrl.startsWith('/api/')) {
      socket.destroy();
      return;
    }

    if (!backendReady) {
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

    const upstream = net.connect(PYTHON_PORT, PYTHON_HOST, () => {
      const headerLines = [`${req.method || 'GET'} ${reqUrl} HTTP/${req.httpVersion || '1.1'}`];
      for (let i = 0; i < req.rawHeaders.length; i += 2) {
        const key = req.rawHeaders[i];
        const val = req.rawHeaders[i + 1];
        if (key.toLowerCase() === 'host') {
          headerLines.push(`${key}: ${PYTHON_HOST}:${PYTHON_PORT}`);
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
    });

    const teardown = () => {
      if (!socket.destroyed) socket.destroy();
      if (!upstream.destroyed) upstream.destroy();
    };
    upstream.on('error', teardown);
    upstream.on('close', teardown);
    socket.on('error', teardown);
    socket.on('close', teardown);
  });

  await backendStartupPromise;
}

startServer().catch((err) => {
  console.error('Failed to start KubeContext server:', err);
  process.exit(1);
});
