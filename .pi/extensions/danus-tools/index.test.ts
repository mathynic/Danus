import { afterEach, describe, expect, it } from "vitest";
import {
	DanusToolsBridge,
	REPO_ROOT,
	assertUniqueTools,
	mapMcpContent,
	pdfReadGuard,
	resolveExecutionConfig,
	verifierReadGuard,
	workerPathGuard,
	type DanusRole,
} from "./index.js";

const expected: Record<DanusRole, string[]> = {
	worker: ["fact_open", "fact_search", "fact_submit", "gm_add", "gm_search", "read_paper_source", "search_arxiv_theorems"],
	verifier: ["read_paper_source", "search_arxiv_theorems"],
	main: [
		"fact_open", "fact_revoke", "fact_search", "gm_add", "gm_search", "paper_revise",
		"paper_subgraph", "paper_verify_math", "paper_write", "read_paper_source",
		"reference_audit", "reference_verify", "search_arxiv_theorems", "summary_write",
	],
};

const bridges: DanusToolsBridge[] = [];
afterEach(async () => {
	await Promise.all(bridges.splice(0).map((bridge) => bridge.close()));
});

function config(role: DanusRole) {
	const profile = role === "worker" ? "worker_json" : role === "verifier" ? "verifier_text" : "main_interactive";
	return resolveExecutionConfig({
		...process.env,
		DANUS_ROLE: role,
		DANUS_EXECUTION_PROFILE: profile,
		DANUS_PROJECT_DIR: process.env.DANUS_PROJECT_DIR || `${process.env.DANUS_RUNTIME}/projects/pi-extension-test`,
		DANUS_AUTHOR: "pi_extension_test",
	});
}

describe("role and profile gate", () => {
	it("fails closed on missing, unknown, or mismatched values", () => {
		expect(() => resolveExecutionConfig({})).toThrow(/requires DANUS_ROLE/);
		expect(() => resolveExecutionConfig({ DANUS_ROLE: "all", DANUS_EXECUTION_PROFILE: "worker_json" })).toThrow();
		expect(() => resolveExecutionConfig({ DANUS_ROLE: "verifier", DANUS_EXECUTION_PROFILE: "worker_json" })).toThrow(/requires DANUS_EXECUTION_PROFILE/);
	});

	it("requires the worker identity and truth endpoint", () => {
		expect(() => resolveExecutionConfig({ DANUS_ROLE: "worker", DANUS_EXECUTION_PROFILE: "worker_json" })).toThrow(/DANUS_PROJECT_DIR/);
	});

	it("allows the isolated networked author only through the verifier role", () => {
		const config = resolveExecutionConfig({
			DANUS_ROLE: "verifier",
			DANUS_EXECUTION_PROFILE: "author_networked_text",
		});
		expect(config.profile).toBe("author_networked_text");
		expect(() => resolveExecutionConfig({
			DANUS_ROLE: "worker",
			DANUS_EXECUTION_PROFILE: "author_networked_text",
		})).toThrow(/requires DANUS_EXECUTION_PROFILE/);
	});
});

describe("real MCP role discovery", () => {
	for (const role of ["worker", "verifier", "main"] as const) {
		it(`exposes exactly the ${role} tools and cleans up children`, async () => {
			const bridge = new DanusToolsBridge(config(role));
			bridges.push(bridge);
			await bridge.start();
			expect(bridge.toolNames()).toEqual(expected[role]);
			const pids = bridge.childPids();
			expect(pids.length).toBe(role === "main" ? 3 : 1);
			if (role === "main") {
				await expect(bridge.callTool("fact_submit", {})).rejects.toThrow(/not available/);
			}
			if (role === "verifier") {
				await expect(bridge.callTool("gm_add", {})).rejects.toThrow(/not available/);
				await expect(bridge.callTool("search_arxiv_theorems", {})).rejects.toThrow(/MCP tool .* failed/);
			}
			await bridge.close();
			for (const pid of pids) expect(() => process.kill(pid, 0)).toThrow();
		}, 90_000);
	}

	it("surfaces a child that exits during startup", async () => {
		const broken = config("verifier");
		broken.python = "/definitely/not/a/python";
		const bridge = new DanusToolsBridge(broken);
		bridges.push(bridge);
		await expect(bridge.start()).rejects.toThrow(/failed to start MCP server gateway/);
	});

	it("reconnects once when an MCP child dies between calls", async () => {
		const bridge = new DanusToolsBridge(config("verifier"));
		bridges.push(bridge);
		await bridge.start();
		const oldPid = bridge.childPids()[0];
		process.kill(oldPid, "SIGTERM");
		await new Promise((resolve) => setTimeout(resolve, 100));
		// Invalid args make the replacement server return a deterministic tool
		// error without issuing an external theorem-search request.
		await expect(bridge.callTool("search_arxiv_theorems", {})).rejects.toThrow(/MCP tool .* failed/);
		expect(bridge.childPids()[0]).not.toBe(oldPid);
	}, 30_000);
});

describe("transport adapters", () => {
	it("maps text and image blocks", () => {
		expect(mapMcpContent([
			{ type: "text", text: "ok" },
			{ type: "image", data: "AA==", mimeType: "image/png" },
		])).toEqual([
			{ type: "text", text: "ok" },
			{ type: "image", data: "AA==", mimeType: "image/png" },
		]);
	});

	it("rejects duplicate names instead of overwriting", () => {
		const tool = { name: "same", inputSchema: { type: "object" } } as never;
		expect(() => assertUniqueTools([
			{ server: "one", tools: [tool] },
			{ server: "two", tools: [tool] },
		])).toThrow(/duplicate MCP tool same/);
	});

	it("blocks raw built-in read on .pdf files when read_paper_source is available", () => {
		const tools = new Set(["read_paper_source", "search_arxiv_theorems"]);
		const blocked = pdfReadGuard({ toolName: "read", input: { path: "downloads/paper.PDF" } }, tools);
		expect(blocked?.block).toBe(true);
		expect(blocked?.reason).toContain("read_paper_source");
		expect(pdfReadGuard({ toolName: "read", input: { path: "downloads/paper.tex" } }, tools)).toBeUndefined();
		expect(pdfReadGuard({ toolName: "read", input: { path: "downloads/paper.pdf" } }, new Set())).toBeUndefined();
	});

	it("scopes verifier read to fact graph, global glossary, and verify skills while blocking sensitive files", () => {
		const agentHome = `${REPO_ROOT}/danus/verify/agent`;
		// Allowed verification reads
		expect(verifierReadGuard(
			{ toolName: "read", input: { path: `${REPO_ROOT}/runtime/projects/demo/fact_graph/facts/abcd1234abcd1234.md` } },
			"verifier", REPO_ROOT, {}, agentHome,
		)).toBeUndefined();
		expect(verifierReadGuard(
			{ toolName: "read", input: { path: `${REPO_ROOT}/danus/core/glossary_global.json` } },
			"verifier", REPO_ROOT, {}, agentHome,
		)).toBeUndefined();
		expect(verifierReadGuard(
			{ toolName: "read", input: { path: "AGENTS.md" } },
			"verifier", REPO_ROOT, {}, agentHome,
		)).toBeUndefined();
		expect(verifierReadGuard(
			{ toolName: "read", input: { path: `${REPO_ROOT}/agents/skills/verify/verify-sequential-statements/SKILL.md` } },
			"verifier", REPO_ROOT, {}, agentHome,
		)).toBeUndefined();

		// Blocked sensitive & out-of-scope reads
		for (const forbidden of [
			`${REPO_ROOT}/OPERATOR.md`,
			`${REPO_ROOT}/config/danus.env`,
			`${REPO_ROOT}/runtime/pi-agent/auth.json`,
			`${REPO_ROOT}/ARCHITECTURE.md`,
			`${REPO_ROOT}/danus/verify/server.py`,
		]) {
			const res = verifierReadGuard(
				{ toolName: "read", input: { path: forbidden } },
				"verifier", REPO_ROOT, {}, agentHome,
			);
			expect(res?.block, forbidden).toBe(true);
		}

		// Non-verifier roles are untouched by verifierReadGuard
		expect(verifierReadGuard(
			{ toolName: "read", input: { path: `${REPO_ROOT}/OPERATOR.md` } },
			"main", REPO_ROOT, {}, agentHome,
		)).toBeUndefined();
	});

	it("enforces worker workspace and project boundaries on read/write/edit", () => {
		const projectDir = `${REPO_ROOT}/runtime/projects/demo`;
		const workerHome = `${projectDir}/workers/high`;
		const env = { DANUS_PROJECT_DIR: projectDir };

		// Allowed reads inside worker home, own PROBLEM.md, own fact_graph, worker contract/skills
		for (const ok of [
			"TASK.md",
			"PROBLEM.md",
			"local_memory/notes.jsonl",
			`${projectDir}/PROBLEM.md`,
			`${projectDir}/fact_graph/facts/abcd1234abcd1234.md`,
			`${REPO_ROOT}/agents/contracts/worker.md`,
			`${REPO_ROOT}/agents/skills/worker/verify-proof/SKILL.md`,
		]) {
			expect(
				workerPathGuard({ toolName: "read", input: { path: ok } }, "worker", REPO_ROOT, env, workerHome),
				ok,
			).toBeUndefined();
		}

		// Allowed writes inside worker local_memory
		expect(workerPathGuard(
			{ toolName: "write", input: { path: "local_memory/scratch/check.py" } },
			"worker", REPO_ROOT, env, workerHome,
		)).toBeUndefined();

		// Blocked sensitive & out-of-scope reads
		for (const forbidden of [
			"../../../..//OPERATOR.md",
			`${REPO_ROOT}/OPERATOR.md`,
			`${REPO_ROOT}/config/danus.env`,
			`${REPO_ROOT}/runtime/pi-agent/auth.json`,
			`${REPO_ROOT}/runtime/.danus-initialized`,
			`${projectDir}/workers/high2/local_memory/notes.jsonl`,
			`${REPO_ROOT}/runtime/projects/other/PROBLEM.md`,
			`${projectDir}/global_memory/master_guidance.jsonl`,
			`${REPO_ROOT}/AGENTS.md`,
		]) {
			const res = workerPathGuard(
				{ toolName: "read", input: { path: forbidden } },
				"worker", REPO_ROOT, env, workerHome,
			);
			expect(res?.block, forbidden).toBe(true);
		}

		// Blocked writes/edits outside worker home or on read-only control/contract files
		for (const forbiddenWrite of [
			"TASK.md",
			"AGENTS.md",
			"PROBLEM.md",
			".role",
			".status.json",
			"../../PROBLEM.md",
			`${projectDir}/fact_graph/facts/fake.md`,
			`${REPO_ROOT}/OPERATOR.md`,
		]) {
			const res = workerPathGuard(
				{ toolName: "edit", input: { path: forbiddenWrite } },
				"worker", REPO_ROOT, env, workerHome,
			);
			expect(res?.block, forbiddenWrite).toBe(true);
		}

		// Non-worker roles are untouched by workerPathGuard
		expect(workerPathGuard(
			{ toolName: "read", input: { path: `${REPO_ROOT}/OPERATOR.md` } },
			"main", REPO_ROOT, env, workerHome,
		)).toBeUndefined();
	});
});
