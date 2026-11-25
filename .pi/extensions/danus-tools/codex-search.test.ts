import { describe, it, expect, vi } from "vitest";
import { search } from "../web-search/index.js";

const env = { DANUS_ROLE: "verifier", DANUS_EXECUTION_PROFILE: "verifier_text",
  DANUS_WEB_SEARCH_BACKEND: "codex_cli", DANUS_CODEX_SEARCH_PYTHON: "/nonexistent/python" };

describe("Codex CLI selection", () => {
  it("dispatches to the bridge and fails honestly without HTTP fallback", async () => {
    const fetcher = vi.fn<typeof fetch>();
    expect((await search("paper", 1, undefined, env, fetcher)).error).toBe("bridge_unavailable");
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("allows main research but keeps offline authoring gated", async () => {
    expect((await search("paper", 1, undefined, {
      ...env, DANUS_ROLE: "main", DANUS_EXECUTION_PROFILE: "main_interactive",
    })).error).toBe("bridge_unavailable");
    expect((await search("paper", 1, undefined, {
      ...env, DANUS_ROLE: "verifier", DANUS_EXECUTION_PROFILE: "author_offline_text",
    })).error).toBe("profile_not_allowed");
  });
  it("rejects invalid inputs before spawning", async () => {
    expect((await search("", 1, undefined, env)).error).toBe("invalid_query");
    expect((await search("paper", 11, undefined, env)).error).toBe("invalid_count");
  });
  it("honors cancellation before spawning", async () => {
    const controller = new AbortController(); controller.abort();
    expect((await search("paper", 1, controller.signal, env)).error).toBe("cancelled");
  });
  it("handles concurrent parallel codex_cli calls without loader/fileURLToPath crashes", async () => {
    const results = await Promise.all([
      search("paper one", 2, undefined, env),
      search("paper two", 2, undefined, env),
      search("paper three", 2, undefined, env),
    ]);
    for (const r of results) {
      expect(r.status).toBe("unavailable");
      expect(r.error).toBe("bridge_unavailable");
    }
  });
});
