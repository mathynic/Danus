import { spawn, execFileSync } from "node:child_process";
import path from "node:path";
import * as nodeUrl from "node:url";
import type { Envelope } from "./index.ts";

function resolveBridgeScriptPath(): string {
  // Resolve safely across ESM (Node/vitest) and CJS-transpiled extension loaders (Pi/jiti),
  // where `node:url` named vs default exports or `import.meta.url` can differ.
  const maybeFileURLToPath =
    typeof nodeUrl?.fileURLToPath === "function"
      ? nodeUrl.fileURLToPath
      : (nodeUrl as unknown as { default?: { fileURLToPath?: (u: string | URL) => string } })?.default?.fileURLToPath;
  if (typeof maybeFileURLToPath === "function" && typeof import.meta?.url === "string" && import.meta.url) {
    return maybeFileURLToPath(new URL("../../../scripts/codex_web_search.py", import.meta.url));
  }
  const cjsDir = typeof __dirname === "string" ? __dirname : process.cwd();
  return path.resolve(cjsDir, "../../../scripts/codex_web_search.py");
}

const DEFAULT_BRIDGE_SCRIPT = resolveBridgeScriptPath();

type Env = Record<string, string | undefined>;
export async function codexSearch(query: string, count: number, signal: AbortSignal | undefined, env: Env): Promise<Envelope> {
  const failure = (error: string): Envelope => ({ status: "unavailable", backend: "codex_cli", untrusted: true, results: [], error });
  if (signal?.aborted) return failure("cancelled");
  const python = env.DANUS_CODEX_SEARCH_PYTHON || env.DANUS_PY || (process.platform === "win32" ? "python" : "python3");
  let script = DEFAULT_BRIDGE_SCRIPT;
  // WSL can invoke the installed Windows CLI via native Python. Convert only
  // our fixed helper path, never model-supplied data or a shell command string.
  if (process.platform !== "win32" && python.toLowerCase().endsWith(".exe")) {
    try { script = execFileSync("wslpath", ["-w", script], { encoding: "utf8", timeout: 5000 }).trim(); }
    catch { return failure("bridge_path_unavailable"); }
  }
  return new Promise(resolve => {
    const child = spawn(python, ["-I", "-u", script], { stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
    const chunks: Buffer[] = [];
    let size = 0;
    let stopped: string | undefined;
    let killTimer: ReturnType<typeof setTimeout> | undefined;
    const stop = (reason: string) => {
      if (stopped) return;
      stopped = reason;
      // EOF cancels the Python bridge's owned Codex process tree, including
      // when Pi itself exits. Allow the bridge time to reap that process.
      child.stdin.end();
      killTimer = setTimeout(() => child.kill(), 12000);
    };
    const abort = () => stop("cancelled");
    signal?.addEventListener("abort", abort, { once: true });
    const timer = setTimeout(() => stop("timeout"), 190000);
    const finish = (value: Envelope) => {
      clearTimeout(timer); if (killTimer) clearTimeout(killTimer);
      signal?.removeEventListener("abort", abort);
      resolve(value);
    };
    child.stdout.on("data", (part: Buffer) => {
      size += part.length;
      if (size > 1048576) stop("output_too_large"); else chunks.push(part);
    });
    child.stderr.on("data", (part: Buffer) => {
      size += part.length;
      if (size > 1048576) stop("output_too_large");
      // Never forward raw CLI/bridge diagnostics or authentication details.
    });
    child.stdin.on("error", () => {}); // Early bridge exit is handled by close.
    child.on("error", () => finish(failure("bridge_unavailable")));
    child.on("close", code => {
      if (stopped) return finish(failure(stopped));
      if (code !== 0) return finish(failure("bridge_failed"));
      try {
        const value = JSON.parse(Buffer.concat(chunks).toString("utf8"));
        if (!value || value.backend !== "codex_cli" || value.untrusted !== true ||
            !["ok", "unavailable", "rate_limited", "error"].includes(value.status) ||
            !Array.isArray(value.results) || value.results.length > count)
          return finish(failure("invalid_bridge_result"));
        finish(value);
      } catch { finish(failure("invalid_bridge_result")); }
    });
    // Keep stdin open after the request: it is also the parent-liveness channel.
    child.stdin.write(JSON.stringify({ query, count,
      binary: env.DANUS_CODEX_SEARCH_BIN || "",
      auth_home: env.DANUS_CODEX_SEARCH_HOME || "",
      model: env.DANUS_CODEX_SEARCH_MODEL || "gpt-5.6-luna",
      thinking: env.DANUS_CODEX_SEARCH_THINKING || "low",
    }) + "\n");
    if (signal?.aborted) abort();
  });
}
